"""Read-only LTU-XR point-to-point radio monitoring for station workspaces."""

import json
import re
import secrets
from dataclasses import dataclass
from ipaddress import AddressValueError, IPv4Address

from PySide6.QtCore import QCryptographicHash, QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import (
    QHttpMultiPart,
    QHttpPart,
    QNetworkAccessManager,
    QNetworkProxy,
    QNetworkReply,
    QNetworkRequest,
    QSslError,
)

from .ltu_keychain import radio_address


@dataclass(frozen=True)
class RadioReading:
    signal_dbm: float | None
    capacity_mbps: float | None
    ideal_mbps: float | None
    used_mbps: float | None

    @property
    def signal_color(self):
        if self.signal_dbm is None:
            return "offline"
        if self.signal_dbm >= -65:
            return "good"
        return "fair" if self.signal_dbm >= -75 else "bad"

    @property
    def bar_fractions(self):
        if not self.capacity_mbps:
            return 0.0, 0.0
        scale = max(self.ideal_mbps or 0, self.capacity_mbps)
        return self.capacity_mbps / scale, min(self.used_mbps or 0, self.capacity_mbps) / scale


def _rate(value):
    # Reject JSON flags, negative sentinels and non-finite/overflowing measurements.
    return type(value) in (int, float) and 0 <= value < 1e12


@dataclass(frozen=True)
class RadioEndpoint:
    role: str
    address: str
    mac: str
    signal_dbm: float | None
    model: str


def _mac(value):
    if isinstance(value, str) and re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        return value.upper()
    return ""


def _signal(value):
    return value if type(value) in (int, float) and -150 <= value < 0 else None


def radio_endpoints(data, address, reading):
    """Only a current associated peer may be displayed. Never connect to a reported address."""
    wireless = data["wireless"]
    mode = wireless.get("mode")
    roles = ("Station", "Access point") if mode == "sta-ptp" else (
        ("Access point", "Station") if mode == "ap-ptp" else ("Radio", "Peer"))
    interfaces = data.get("interfaces")
    macs = {}
    if isinstance(interfaces, list):
        for interface in interfaces:
            if isinstance(interface, dict) and interface.get("ifname") in ("ath0", "br0"):
                macs[interface["ifname"]] = _mac(interface.get("hwaddr"))
    managed = RadioEndpoint(roles[0], address, macs.get("ath0") or macs.get("br0", ""),
                            reading.signal_dbm if reading else None, "LTU-XR")
    if reading is None:
        return managed, None
    peer = wireless["sta"][0]
    remote = peer.get("remote")
    if not isinstance(remote, dict):
        remote = {}
    ips = remote.get("ipaddr")
    candidates = ips if isinstance(ips, list) else [ips]
    peer_address = ""
    for candidate in [*candidates, peer.get("lastip")]:
        if not isinstance(candidate, str):
            continue
        try:
            ip = IPv4Address(candidate)
        except AddressValueError:
            continue
        if not (ip.is_unspecified or ip.is_multicast or ip.is_loopback) and str(ip) != address:
            peer_address = str(ip)
            break
    model = remote.get("devmodel")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9 ._-]{1,24}", model):
        model = ""
    return managed, RadioEndpoint(roles[1], peer_address, _mac(peer.get("mac")),
                                  _signal(remote.get("signal")), model)


def parse_status(data):
    """Return None for an unassociated radio. Reject unrelated management replies."""
    if not isinstance(data, dict) or not isinstance(data.get("host"), dict):
        raise TypeError("Invalid status")
    wireless = data.get("wireless")
    if data["host"].get("devmodel") != "LTU-XR" or not isinstance(wireless, dict):
        raise ValueError("Expected LTU-XR status")
    peers = wireless.get("sta")
    if (wireless.get("count") != 1 or not isinstance(peers, list) or len(peers) != 1
            or not isinstance(peers[0], dict)):
        return None
    # Station firmware reports RUN as 5. AP association is indicated by the peer count.
    if wireless.get("mode") == "sta-ptp" and wireless.get("rstatus") != 5:
        return None
    # The positive "rssi" field is relative to the noise floor. "signal" is in dBm.
    signal = _signal(peers[0].get("signal"))
    polling, stats = wireless.get("polling"), wireless.get("stats")
    if not isinstance(polling, dict) or not isinstance(stats, dict):
        raise TypeError("Missing LTU-XR statistics")
    capacity = polling.get("combined_cap")
    ideal = polling.get("combined_cap_ideal")
    rx, tx = stats.get("rx_throughput"), stats.get("tx_throughput")
    # Combined rates count both directions once. Capacity is kbit/s, traffic is bit/s.
    return RadioReading(
        signal,
        capacity / 1000 if _rate(capacity) else None,
        ideal / 1000 if _rate(ideal) and ideal > 0 else None,
        (rx + tx) / 1_000_000 if _rate(rx) and _rate(tx) else None,
    )


def associations(data, address):
    """Expose each reported association. Whole-radio throughput is valid only for one peer."""
    reading = parse_status(data)
    managed, peer = radio_endpoints(data, address, reading)
    if peer:
        return managed, [(peer, reading)]
    wireless = data["wireless"]
    peers, count = wireless.get("sta"), wireless.get("count")
    if (type(count) is not int or not 2 <= count <= 4 or not isinstance(peers, list)
            or len(peers) != count or not all(isinstance(p, dict) for p in peers)
            or wireless.get("mode") in ("sta-ptp", "ap-ptp")):
        return managed, []
    links = []
    for entry in peers:
        reading = RadioReading(_signal(entry.get("signal")), None, None, None)
        one = dict(data, wireless=dict(wireless, sta=[entry]))
        _, peer = radio_endpoints(one, address, reading)
        links.append((peer, reading))
    return managed, links


class RadioPoller(QObject):
    """One asynchronous HTTPS session per radio, independent of mission heartbeats."""

    changed = Signal()

    def __init__(self, address, username, password, parent=None, *, fingerprint=None):
        super().__init__(parent)
        self.address = radio_address(address)
        self.username = username
        self._password = password
        self.reading = None
        self.managed = self.peer = None
        self.links = []
        self.status = "Connecting…"
        self._fingerprint = fingerprint
        self.trusted = fingerprint is not None
        self._changed_certificate = False
        self._reply = None
        self._authenticated = False
        self._manager = QNetworkAccessManager(self)
        self._manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self._poll)
        self._expiry = QTimer(self, singleShot=True, interval=6000)
        self._expiry.timeout.connect(lambda: self._report("Stale"))

    def start(self):
        self._timer.start()
        self._poll()

    @property
    def verified_pin(self):
        return self._fingerprint if self._authenticated and self.trusted and self._password else None

    @property
    def pending_pin(self):
        if self.status == "Verify radio" and not self.trusted and self._fingerprint:
            return self._fingerprint.hex(":").upper()
        return ""

    def trust(self):
        if self.pending_pin and self._password and self._reply is None:
            self.trusted = True
            self._report("Connecting…")
            self._timer.start()
            self._request("submit")

    def stop(self):
        self._timer.stop()
        self._expiry.stop()
        self._password = ""
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
        self._manager.clearConnectionCache()

    def _report(self, status, reading=None, endpoints=(None, None), *, links=None):
        self.status, self.reading = status, reading
        self.managed, self.peer = endpoints
        self.links = links if links is not None else ([(self.peer, reading)] if self.peer and reading else [])
        if reading is None and not self.links:
            self._expiry.stop()
        else:
            self._expiry.start()
        self.changed.emit()

    def _poll(self):
        if self._reply is None and not self.pending_pin:
            self._request("status" if self._authenticated else "login")

    def _request(self, step):
        if step == "submit" and not self.trusted:
            raise RuntimeError("Radio certificate must be approved before login")
        path = "status.cgi" if step == "status" else "login.cgi"
        request = QNetworkRequest(QUrl(f"https://{self.address}/{path}"))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        if step == "submit":
            form = QHttpMultiPart(QHttpMultiPart.ContentType.FormDataType)
            # LTU v1.5.7's CGI parser expects an unquoted multipart boundary.
            boundary = secrets.token_hex(16).encode()
            form.setBoundary(boundary)
            request.setRawHeader(b"Content-Type", b"multipart/form-data; boundary=" + boundary)
            for name, value in (("username", self.username), ("password", self._password)):
                part = QHttpPart()
                part.setRawHeader(b"Content-Disposition", f'form-data; name="{name}"'.encode())
                part.setBody(value.encode())
                form.append(part)
            reply = self._manager.post(request, form)
            form.setParent(reply)
        else:
            reply = self._manager.get(request)
        self._reply = reply
        reply.setReadBufferSize(256 * 1024)
        reply.sslErrors.connect(self._check_certificate)
        reply.encrypted.connect(self._encrypted)
        reply.finished.connect(lambda: self._finished(reply, step))
        QTimer.singleShot(5000, reply, reply.abort)

    def _matches_certificate(self, reply):
        cert = reply.sslConfiguration().peerCertificate()
        if cert.isNull():
            return False
        fingerprint = bytes(cert.digest(QCryptographicHash.Algorithm.Sha256))
        if self._fingerprint is None:
            self._fingerprint = fingerprint
        self._changed_certificate = self._fingerprint != fingerprint
        return not self._changed_certificate

    def _encrypted(self):
        # A replacement server with a system-trusted certificate would not emit
        # sslErrors. Check every new TLS connection before sending credentials.
        reply = self.sender()
        if not self._matches_certificate(reply):
            reply.abort()

    def _check_certificate(self, errors):
        allowed = {QSslError.SelfSignedCertificate, QSslError.HostNameMismatch,
                   QSslError.CertificateUntrusted, QSslError.SelfSignedCertificateInChain}
        reply = self.sender()
        if all(error.error() in allowed for error in errors) and self._matches_certificate(reply):
            reply.ignoreSslErrors(errors)

    def _finished(self, reply, step):
        reply.deleteLater()
        if reply is not self._reply:
            return
        self._reply = None
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        denied = code in (401, 403, 301, 302, 303, 307, 308)
        if step == "status" and code == 200 and b"text/html" in bytes(reply.rawHeader("Content-Type")):
            denied = True
        if self._changed_certificate:
            self.stop()
            self._report("Certificate changed")
        elif denied and step == "status" and self._authenticated:
            self._authenticated = False
            self._request("login")
        elif step == "submit" and code in (200, 302, 303):
            self._request("status")
        elif denied:
            self.stop()
            self._report("Login failed")
        elif reply.error() == QNetworkReply.NetworkError.SslHandshakeFailedError:
            self.stop()
            self._report("TLS error")
        elif code != 200 or reply.error() != QNetworkReply.NetworkError.NoError:
            self._report("Unreachable")
        elif step == "login":
            if not self._matches_certificate(reply):
                self.stop()
                self._report("TLS error")
                return
            if not self.trusted:
                self._timer.stop()
                self._report("Verify radio")
            else:
                self._request("submit")
        else:
            try:
                data = json.loads(bytes(reply.readAll()))
                managed, links = associations(data, self.address)
            except (TypeError, ValueError, RecursionError):
                self._report("Invalid status")
                return
            self._authenticated = True
            peer, reading = links[0] if len(links) == 1 else (None, None)
            self._report("Connected" if links else "No peer", reading, (managed, peer), links=links)
