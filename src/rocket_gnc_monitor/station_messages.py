"""Short, session-local messages between live Base and Away applications."""
from collections import deque
from dataclasses import dataclass, field
import re
import time
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout)


MAX_LENGTH = 280


def station_name(station):
    return "Base" if station == "launch" else station.upper()


def identity(info):
    return info["node_id"], info["boot_id"]


def address(info):
    return dict(node=info["node_id"], boot=info["boot_id"], station=info["station"])


def valid_text(text):
    return isinstance(text, str) and 0 < len(text) <= MAX_LENGTH and text.isprintable() and bool(text.strip())


@dataclass
class Message:
    key: str
    sender: str
    text: str
    recipients: dict = field(default_factory=dict)
    received: set = field(default_factory=set)
    timestamp: str = field(default_factory=lambda: time.strftime("%H:%M:%S"))
    deadline: float = field(default_factory=lambda: time.monotonic() + 5)

    def display(self):
        line = f"{self.timestamp}    {self.sender}\n{self.text}"
        if not self.recipients:
            return line
        pending = "Unconfirmed" if time.monotonic() >= self.deadline else "Sending"
        states = [f"{name} · {'Delivered' if key in self.received else pending}"
                  for key, name in self.recipients.items()]
        return line + "\n" + "    ".join(states)


class StationMessages:
    def __init__(self, bridge):
        self.bridge = bridge
        self.history = deque(maxlen=100)
        self.unread = 0

    def targets(self):
        runtime = self.bridge.runtime
        targets = {}
        if not runtime.mission_id or runtime.source_mode != "live":
            return targets
        for peer in self.bridge.peers:
            info = peer.get("info") or {}
            if (peer.get("state") == "ONLINE" and peer.get("synchronized") and not peer.get("conflict")
                    and info.get("mission_id") == runtime.mission_id and info.get("source_mode") == "live"
                    and info.get("vehicle_mode") == runtime.vehicle_mode
                    and info.get("capabilities", {}).get("station_messages") is True
                    and (info["station"] == "launch") != (runtime.station == "launch")):
                targets[identity(info)] = info
        return targets

    def send(self, stations, text):
        text = text.strip()
        if not valid_text(text):
            raise ValueError(f"Enter a single line of up to {MAX_LENGTH} characters.")
        targets = [info for info in self.targets().values() if info["station"] in stations]
        if not targets or set(stations) != {item["station"] for item in targets}:
            raise ValueError("Check the selected stations. Each recipient needs a live mission connection.")
        names = ", ".join(station_name(station) for station in sorted(stations))
        message = Message(uuid.uuid4().hex, f"You → {names}", text)
        for info in targets:
            role = "Video" if info["role"] == "video" else "Telemetry"
            message.recipients[identity(info)] = f"{station_name(info['station'])} {role}"
            self.bridge.runtime.send_direct("station.message", {**address(info), "id": message.key, "text": text})
        self.history.append(message)

    def receive(self, event, info):
        payload = event["payload"]
        key = payload.get("id")
        if (not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key)
                or event["boot_id"] != info["boot_id"] or identity(info) not in self.targets()):
            return
        if event["kind"] == "station.receipt":
            for message in reversed(self.history):
                if message.key == key and identity(info) in message.recipients:
                    message.received.add(identity(info))
                    return
            return
        if not valid_text(payload.get("text")):
            return
        role = "Video" if info["role"] == "video" else "Telemetry"
        sender = f"{station_name(info['station'])} · {role}"
        if not any(msg.key == key and msg.sender == sender for msg in self.history):
            self.history.append(Message(key, sender, payload["text"]))
            self.unread += 1
        self.bridge.runtime.send_direct("station.receipt", {**address(info), "id": key})


class MessagesDialog(QDialog):
    def __init__(self, bridge, parent):
        super().__init__(parent)
        self.bridge = bridge
        self.inbox = None
        self.resize(580, 400)
        self.setStyleSheet("""
            QDialog { font-size: 13px; }
            QPlainTextEdit { font-size: 13px; padding: 8px; border-radius: 5px; }
            QLineEdit { font-size: 13px; padding: 8px; }
            QCheckBox { font-size: 13px; padding: 4px; }
            QPushButton { padding: 8px 16px; }
        """)
        layout = QVBoxLayout(self)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setObjectName("section")
        layout.addWidget(self.heading)
        self.thread = QPlainTextEdit()
        self.thread.setReadOnly(True)
        self.thread.setAccessibleName("Station messages")
        self.thread.setPlaceholderText("Messages from this live session will appear here.")
        layout.addWidget(self.thread, 1)
        recipients = QHBoxLayout()
        recipients.addWidget(QLabel("To"))
        self.boxes = {}
        if bridge.runtime.station == "launch":
            for station in ("gs1", "gs2", "gs3", "gs4"):
                box = QCheckBox(station.upper())
                self.boxes[station] = box
                recipients.addWidget(box)
                box.toggled.connect(self.update_send)
        else:
            recipients.addWidget(QLabel("Base"))
        recipients.addStretch()
        self.count = QLabel()
        recipients.addWidget(self.count)
        layout.addLayout(recipients)
        compose = QHBoxLayout()
        self.draft = QLineEdit()
        self.draft.setAccessibleName("Message")
        self.draft.setPlaceholderText("Write a message…")
        self.draft.setMaxLength(MAX_LENGTH)
        self.draft.textChanged.connect(self.update_send)
        self.draft.returnPressed.connect(self.send)
        compose.addWidget(self.draft, 1)
        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("primary")
        self.send_button.setAutoDefault(False)
        self.send_button.clicked.connect(self.send)
        compose.addWidget(self.send_button)
        layout.addLayout(compose)
        self.hint = QLabel()
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.setWindowTitle("Messages")
        self.refresh()

    def selected(self):
        if not self.boxes:
            return {"launch"}
        return {station for station, box in self.boxes.items() if box.isChecked()}

    def update_send(self):
        selected = self.selected()
        self.count.setText(f"{len(self.draft.text())} / {MAX_LENGTH}")
        self.send_button.setEnabled(bool(selected) and selected <= self.online and valid_text(self.draft.text()))

    def send(self):
        if not self.send_button.isEnabled():
            return
        try:
            self.inbox.send(self.selected(), self.draft.text())
        except ValueError as exc:
            self.hint.setText(str(exc))
            return
        self.draft.clear()
        self.refresh()

    def refresh(self):
        if self.inbox is not self.bridge.messages:
            self.inbox = self.bridge.messages
            self.online = set()
            self.draft.clear()
            for box in self.boxes.values():
                box.setChecked(False)
        runtime = self.bridge.runtime
        title = self.bridge.config.get("mission_title") or (runtime.mission_id or "")[:8]
        self.heading.setText(f"{title} · {station_name(runtime.station)}" if title else "Station messages")
        self.online = {info["station"] for info in self.inbox.targets().values()}
        for station, box in self.boxes.items():
            box.setEnabled(station in self.online or box.isChecked())
            box.setText(station.upper() + (" · offline" if box.isChecked() and station not in self.online else ""))
        if not runtime.mission_id or runtime.source_mode != "live":
            hint = "Join a live mission in Missions to send messages."
        elif not self.online:
            hint = "Waiting for a connected Away station." if self.boxes else "Waiting for Base."
        elif self.selected() - self.online:
            hint = "A selected station went offline. Clear its selection or wait for it to reconnect."
        else:
            hint = "Delivery is confirmed by the receiving app."
        self.hint.setText(hint)
        self.update_send()
        body = "\n\n".join(message.display() for message in self.inbox.history)
        if self.thread.toPlainText() != body:
            scroll = self.thread.verticalScrollBar()
            at_end = scroll.value() == scroll.maximum()
            position = scroll.value()
            self.thread.setPlainText(body)
            scroll.setValue(scroll.maximum() if at_end else position)
        if self.isActiveWindow() and self.isVisible():
            self.inbox.unread = 0
