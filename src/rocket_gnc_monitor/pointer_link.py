"""Live, single-owner antenna control over the existing station subscriptions."""

import queue
import time
import uuid

LEASE_SECONDS = 3.0


def live_peer(bridge, station):
    runtime = bridge.runtime
    if not runtime.mission_id or runtime.source_mode != "live" or runtime.role != "telem":
        return None
    peers = []
    for peer in bridge.peers:
        info = peer.get("info") or {}
        if (info.get("station") == station and info.get("role") == "telem"
                and info.get("mission_id") == runtime.mission_id
                and info.get("vehicle_mode") == runtime.vehicle_mode and info.get("source_mode") == "live"
                and info.get("capabilities", {}).get("pointer_control") is True
                and peer.get("synchronized") and not peer.get("conflict") and peer.get("state") == "ONLINE"):
            peers.append(peer)
    return peers[0] if len(peers) == 1 else None


class AwayPointer:
    """The station wired to the pointer makes the final ownership decision."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.controller = bridge.controller
        self.worker = None
        self.base = None
        self.reset()

    def reset(self):
        c = self.controller
        if c.pointer_remote:
            c.hold("Control returned to Away")
            c.pointer_remote = False
        self.generation = uuid.uuid4().hex
        self.requested = False
        self.last_sequence = 0
        self.last_action = 0
        self.feedback = ""
        self.deadline = 0

    def poll(self, now):
        c = self.controller
        worker = c.workers.get("pointer") if c.pointer_connected else None
        peer = live_peer(self.bridge, "launch")
        base = peer["info"]["boot_id"] if peer else None
        if (worker is not self.worker or base != self.base or
                (c.pointer_remote and now >= self.deadline)):
            self.reset()
            self.worker, self.base = worker, base

    def status(self):
        c = self.controller
        if not self.worker:
            return {}
        pose = c.virtual_pointer.pose if c.virtual_pointer else c.pointer_sent
        if pose is not None:
            pose = [pose[0] % 360, pose[1]] if -360 <= pose[1] <= 360 else None
        reason = c.tracking_unavailable()
        controls = dict(track_reason=reason[:256], gps_frozen=c.frozen_ground is not None,
                        gps_ready=c.ground_connected and c.latest is not None,
                        busy=c.pointer_pending is not None and not c.virtual_pointer, playback=None)
        if c.virtual_pointer and not reason:
            flight = c.virtual_flight
            start, end = map(float, c.reference.points[[0, -1], 0])
            controls["playback"] = dict(start=start, end=end, time=flight.time if flight else start,
                                        speed=flight.speed if flight else 1, playing=bool(flight and flight.playing))
        return dict(pose=pose, virtual=bool(c.virtual_pointer), tracking=c.tracking,
                    controls=controls,
                    base=self.base, generation=self.generation, owner="base" if c.pointer_remote else "away",
                    requested=self.requested, stamp=self.bridge.runtime.mono_ms(),
                    sequence=self.last_action, feedback=self.feedback)

    def request_return(self):
        if self.controller.pointer_remote:
            self.requested = True
            self.controller.log("Away requested antenna control back")

    def receive(self, event, now):
        # The echoed status timestamp uses this station's clock. Late or duplicated
        # commands cannot move a replacement device or survive a control transfer.
        body = event["payload"]
        action, seq, stamp = body.get("action"), body.get("sequence"), body.get("stamp")
        if (not self.worker or not self.base or event["boot_id"] != self.base
                or body.get("generation") != self.generation or event["event_seq"] is not None
                or type(seq) is not int or not self.last_sequence < seq < 2**53
                or not isinstance(stamp, str) or len(stamp) > 20 or not stamp.isdecimal()
                or not 0 <= int(self.bridge.runtime.mono_ms()) - int(stamp) < 2500):
            return
        c = self.controller
        self.last_sequence = seq
        if action == "take" and not c.pointer_remote:
            c.hold("Base took control")
            c.pointer_remote = True
            self.deadline = now + LEASE_SECONDS
            self.last_action = seq
            return
        if not c.pointer_remote:
            return
        if action == "release":
            self.reset()
            return
        if action == "renew":
            self.deadline = now + LEASE_SECONDS
            return
        self.last_action = seq
        self.feedback = ""
        try:
            c.base_pointer_action(action, body.get("angles"), value=body.get("value"))
        except (ValueError, OverflowError, queue.Full) as exc:
            self.feedback = str(exc)[:512] or "Pointer busy"


class BasePointer:
    """Track only the selected, acknowledged Away device. Never replay motion."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.target = None
        self.status = {}
        self.sequence = 0
        self.pending = None
        self.next_renewal = 0
        self.error = ""

    @property
    def controlled(self):
        return self.status.get("owner") == "base" and self.status.get("base") == self.bridge.runtime.boot_id

    @property
    def available(self):
        return bool(self.target and self.status.get("base") == self.bridge.runtime.boot_id)

    def close(self):
        if self.controlled:
            self._send("release")
        self.target = self.pending = None
        self.status = {}

    def poll(self, now):
        selected = self.bridge.controller.selected_away_station
        station = "gs" + selected[-1] if selected else None
        peer = live_peer(self.bridge, station) if station else None
        status = ((peer or {}).get("status") or {}).get("pointer") or {}
        target = None
        if (status.get("availability") == "connected" and isinstance(status.get("generation"), str)
                and now - peer.get("_status_received", 0) < LEASE_SECONDS):
            info = peer["info"]
            target = (station, info["node_id"], info["boot_id"], status["generation"])
        if target != self.target:
            self.close()
            self.target = target
            self.error = ""
        self.status = status if target else {}
        if self.pending:
            seq, deadline = self.pending
            if self.status.get("sequence") == seq:
                self.error = self.status.get("feedback", "")
                self.pending = None
            elif now >= deadline:
                self.error = "No reply from Away"
                self.pending = None
        if self.controlled and now >= self.next_renewal:
            self._send("renew")
            self.next_renewal = now + 0.75

    def _send(self, action, angles=None, value=None):
        station, node, boot, generation = self.target
        self.sequence += 1
        return self.bridge.runtime.send_direct("pointer.control", dict(
            node=node, boot=boot, station=station, generation=generation,
            action=action, angles=angles, sequence=self.sequence, stamp=self.status["stamp"],
            **({"value": value} if value is not None else {})))

    def command(self, action, angles=None, *, target, value=None):
        self.poll(time.monotonic())
        if self.target != target or not self.available or self.controlled != (action != "take"):
            raise ValueError("Check the selected antenna and its control owner")
        if self.pending and action not in ("hold", "release"):
            raise ValueError("Waiting for the Away station")
        if not self._send(action, angles, value):
            raise ValueError("Station connection unavailable")
        self.pending = self.sequence, time.monotonic() + LEASE_SECONDS
        self.error = ""

    @property
    def pose(self):
        return self.status.get("pose")
