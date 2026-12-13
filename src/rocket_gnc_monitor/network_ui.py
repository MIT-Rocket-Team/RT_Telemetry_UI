"""Operator controls for joining an explicit station-network mission."""
from html import escape
import json
import ipaddress
import re

import ifaddr

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSizePolicy, QSpinBox, QTableWidget,
    QTabBar, QTextEdit, QVBoxLayout, QWidget)

from .network.missions import make_invite, mission_code, read_invite
from .network.protocol import STATIONS
from .table_cells import set_cell


SOURCE_HELP = ("Select the telemetry feed for the rocket view, state, tables and plots. "
    "Network feeds do not require serial polling. Best connection checks once per second: "
    "Rocket packet freshness first (full quality at 60 ms or less), then LTU-XR round-trip time. "
    "Unavailable or stale feeds are not selected; manual choices stay fixed.")

CODE_PATTERN = re.compile(r"[A-Za-z0-9]{8}")


def refresh_source_selector(combo, bridge):
    options = bridge.source_options()
    previous = combo.blockSignals(True)
    if options != [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]:
        combo.clear()
        for title, value in options:
            combo.addItem(title, value)
    # The selection can change independently of the list (join or other menu).
    combo.setCurrentIndex(max(0, combo.findData(bridge.source_selection)))
    combo.blockSignals(previous)
    combo.setToolTip(SOURCE_HELP)


class MissionCodeValidator(QValidator):
    def validate(self, text, position):
        value = text.strip()
        if not re.fullmatch(r"[A-Za-z0-9]{0,8}", value):
            return self.State.Invalid, text, position
        state = self.State.Acceptable if len(value) == 8 else self.State.Intermediate
        return state, value.upper(), min(position, len(value))


class MissionCard(QFrame):
    """Current mission and the two computer slots at each site."""

    def __init__(self):
        super().__init__()
        self.setObjectName("missionCard")
        self.setMinimumWidth(380)
        self.setStyleSheet("""
            QFrame#missionCard { background: #000000; border: 1px solid #526074; border-radius: 10px; }
            QFrame#missionCard QLabel { color: #ffffff; background: transparent; border: none; }
            QLabel#missionHeading { font-size: 11px; font-weight: 600; letter-spacing: 1px; }
            QLabel#missionName { font-size: 28px; font-weight: 700; }
            QFrame#missionCard QLabel#computerCount { color: #92f5bc; background: #123124; padding: 4px 10px;
                border-radius: 11px; font-size: 12px; font-weight: 600; }
            QFrame#missionCard QLabel#slotLabel { color: #bbc8d9; font-size: 12px; font-weight: 500; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 15)
        layout.setSpacing(5)
        heading = QHBoxLayout()
        caption = QLabel("MISSION")
        caption.setObjectName("missionHeading")
        heading.addWidget(caption, 1)
        self.count = QLabel()
        self.count.setObjectName("computerCount")
        heading.addWidget(self.count)
        layout.addLayout(heading)
        self.name = QLabel()
        self.name.setObjectName("missionName")
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.name)
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        grid.setContentsMargins(0, 6, 0, 0)
        self.indicators = {}
        for row, (role, title) in enumerate((("telem", "Telemetry"), ("video", "Video")), 1):
            label = QLabel(title)
            label.setObjectName("slotLabel")
            grid.addWidget(label, row, 0)
            for column, station in enumerate(STATIONS, 1):
                site = "Base" if station == "launch" else station.upper()
                if row == 1:
                    label = QLabel(site)
                    label.setObjectName("slotLabel")
                    grid.addWidget(label, 0, column, Qt.AlignmentFlag.AlignCenter)
                    grid.setColumnStretch(column, 1)
                indicator = QLabel()
                indicator.setAccessibleName(f"{site} {title}")
                indicator.setFixedSize(20, 20)
                indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(indicator, row, column, Qt.AlignmentFlag.AlignCenter)
                self.indicators[station, role] = indicator
        layout.addLayout(grid)
        self._connected = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_name()

    def _fit_name(self):
        self.name.setText(self.name.fontMetrics().elidedText(
            self.name.accessibleName(), Qt.TextElideMode.ElideRight, self.name.width()))

    def refresh(self, title, connected):
        if self.name.accessibleName() != title:
            self.name.setAccessibleName(title)
            self.name.setToolTip(f"<span>{escape(title)}</span>")
            self._fit_name()
        if connected == self._connected:
            return
        self._connected = connected
        self.count.setText(f"{len(connected)} / {len(self.indicators)} connected")
        for slot, indicator in self.indicators.items():
            online = slot in connected
            status = "Connected" if online else "Offline"
            indicator.setAccessibleDescription(status)
            indicator.setToolTip(f"{indicator.accessibleName()} · {status}")
            indicator.setText("✓" if online else "")
            indicator.setStyleSheet("border-radius: 10px; font-size: 14px; font-weight: 700; " + (
                "background: #34d47c; color: #072116;" if online else
                "background: #17212c; border: 1px solid #425267;"))


class StationNetworkDialog(QDialog):
    def __init__(self, bridge, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.setWindowTitle("Missions")
        self.resize(820, 580)
        outer = QVBoxLayout(self)
        tabs = QTabBar()
        tabs.setDrawBase(False)
        tabs.addTab("Missions")
        tabs.addTab("Network details")
        outer.addWidget(tabs, 0, Qt.AlignmentFlag.AlignHCenter)
        mission_page, network_page = QWidget(), QWidget()
        # Only the visible page sets the height above the shared station table.
        outer.addWidget(mission_page)
        outer.addWidget(network_page)
        network_page.hide()
        def switch_page(index):
            pages = (mission_page, network_page)
            pages[1 - index].hide()
            pages[index].show()

        tabs.currentChanged.connect(switch_page)
        content = QHBoxLayout(mission_page)
        content.setContentsMargins(6, 5, 6, 2)
        content.setSpacing(16)
        main = QVBoxLayout()
        main.setSpacing(8)
        content.addLayout(main, 1)
        self.mission_card = MissionCard()
        content.addWidget(self.mission_card, 1, Qt.AlignmentFlag.AlignTop)
        self.membership = QLabel()
        self.membership.setTextFormat(Qt.TextFormat.PlainText)
        self.membership.setWordWrap(True)
        main.addWidget(self.membership)
        self.create_row = QWidget()
        form = QFormLayout(self.create_row)
        self.title = QLineEdit()
        self.title.setPlaceholderText("e.g. Balius Ground Test")
        self.title.setMaxLength(64)
        create_row = QHBoxLayout()
        create_row.addWidget(self.title)
        self.create = QPushButton("Create mission")
        self.create.clicked.connect(self.new_mission)
        self.title.returnPressed.connect(self.new_mission)
        self.title.textChanged.connect(lambda value: self.create.setEnabled(bool(value.strip())))
        self.create.setEnabled(False)
        create_row.addWidget(self.create)
        form.addRow("Mission title", create_row)
        self.reopen = QPushButton("Reopen last mission")
        self.reopen.clicked.connect(self.reopen_mission)
        form.addRow(self.reopen)
        main.addWidget(self.create_row)

        self.browse = QWidget()
        browse = QGridLayout(self.browse)
        browse.setColumnStretch(1, 1)
        self.nearby = QComboBox()
        self.nearby.setAccessibleName("Nearby Base missions")
        self.join = QPushButton("Join mission")
        self.join.clicked.connect(self.join_mission)
        choice = QHBoxLayout()
        choice.addWidget(self.nearby, 1)
        choice.addWidget(self.join)
        self.join_code = QLineEdit()
        self.join_code.setValidator(MissionCodeValidator(self.join_code))
        self.join_code.setAccessibleName("Eight-character mission code")
        self.join_code.setPlaceholderText("AB12CD34")
        self.join_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.join_code.setFixedWidth(224)
        self.join_code.setStyleSheet("""
            QLineEdit { font-family: Menlo, Consolas, monospace; font-size: 21px;
                font-weight: bold; letter-spacing: 6px; padding: 9px; border-radius: 6px; }
            QLineEdit:focus { border: 2px solid #52b9ad; }
        """)
        self.code_count = QLabel()
        self.code_count.setObjectName("muted")
        self.join_code.textChanged.connect(self.clear_invite)
        self.join_code.returnPressed.connect(self.join_mission)
        code_row = QHBoxLayout()
        code_row.addWidget(self.join_code)
        code_row.addWidget(self.code_count)
        code_row.addStretch()
        self.invite = QLineEdit()
        self.invite.setPlaceholderText("Paste a full mission invite link")
        self.invite.setMaxLength(4096)
        self.invite.setClearButtonEnabled(True)
        self.lookup = QPushButton("Find mission")
        self.lookup.clicked.connect(self.find_invite)
        self.invite.returnPressed.connect(self.find_invite)
        self.invite.textChanged.connect(self.clear_invite)
        invite_row = QHBoxLayout()
        invite_row.addWidget(self.invite, 1)
        invite_row.addWidget(self.lookup)
        for row, (title, field, controls) in enumerate((
            ("Mission code", self.join_code, code_row),
            ("Nearby missions", self.nearby, choice),
            ("Invite link", self.invite, invite_row),
        )):
            label = QLabel(title)
            label.setBuddy(field)
            browse.addWidget(label, row, 0, Qt.AlignmentFlag.AlignVCenter)
            browse.addLayout(controls, row, 1)
        self.invited = None
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        browse.addWidget(self.message, 3, 0, 1, 2)
        main.addWidget(self.browse)

        self.code = QLabel()
        self.code.setAccessibleName("Mission join code")
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setStyleSheet("font-family: Menlo, Consolas, monospace; font-size: 18px; "
                                "font-weight: bold; letter-spacing: 3px; padding: 5px 9px; "
                                "border: 1px solid #44958e; border-radius: 5px;")
        main.addWidget(self.code, 0, Qt.AlignmentFlag.AlignLeft)
        self.copy_code = QPushButton("Copy code")
        self.copy_code.clicked.connect(self.copy_mission_code)
        self.copy = QPushButton("Copy link")
        self.copy.setToolTip("Share the full invite with Base addresses for older versions or blocked discovery.")
        self.copy.clicked.connect(self.copy_invite)
        self.leave = QPushButton("Leave mission")
        self.leave.clicked.connect(self.leave_mission)
        for action in (self.copy_code, self.copy, self.leave):
            action.setFixedWidth(144)
            main.addWidget(action, 0, Qt.AlignmentFlag.AlignLeft)
        main.addStretch()
        details_layout = QVBoxLayout(network_page)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        details_layout.addWidget(self.status)
        form = QFormLayout()
        address = QHBoxLayout()
        self.host = QLineEdit(bridge.config["network_bind_host"])
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(bridge.config["network_port"])
        address.addWidget(self.host, 1)
        address.addWidget(self.port)
        form.addRow("Listen address / port", address)
        self.discovery = QCheckBox("Discover stations on this local network")
        self.discovery.setChecked(bridge.config["network_discovery"])
        form.addRow(self.discovery)
        self.endpoints = QLineEdit(", ".join(bridge.config["peers"]))
        self.endpoints.setPlaceholderText("http://192.168.1.10:8766, http://[IPv6-address]:8766")
        form.addRow("Manual peer addresses", self.endpoints)
        self.apply_button = QPushButton("Apply network configuration")
        self.apply_button.clicked.connect(self.apply)
        form.addRow(self.apply_button)
        self.source = QComboBox()
        self.source.setAccessibleName("Telemetry display source")
        self.source.setToolTip(SOURCE_HELP)
        self.source.currentIndexChanged.connect(self.source_changed)
        form.addRow("Telemetry display source", self.source)
        details_layout.addLayout(form)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Station / role", "Application", "Mission", "RTT ms", "Rocket age ms ≥", "Address / details"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(max(24, self.table.fontMetrics().height() + 9))
        self.table.setMinimumHeight(self.table.horizontalHeader().sizeHint().height()
                                    + len(self.mission_card.indicators) * self.table.verticalHeader().defaultSectionSize()
                                    + 2 * self.table.frameWidth())
        self.table.itemSelectionChanged.connect(self.show_details)
        outer.addWidget(self.table, 1)
        self.legacy_join = QPushButton("Join selected simulation or replay")
        self.legacy_join.clicked.connect(self.join_selected)
        self.legacy_join.setVisible(bridge.window.profile.station == "base")
        details_layout.addWidget(self.legacy_join)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(85)
        details_layout.addWidget(self.details)
        self.archive = QLabel()
        self.archive.setWordWrap(True)
        details_layout.addWidget(self.archive)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._listener = None
        self._rows = []
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def new_mission(self):
        self.run_action(lambda: self.bridge.publish_mission(self.title.text()))

    def reopen_mission(self):
        recent = self.bridge.config["recent_mission"]
        self.run_action(lambda: self.bridge.publish_mission(recent["title"], reopen=True))

    def leave_mission(self):
        self.run_action(self.bridge.leave_mission)

    def run_action(self, action):
        try:
            action()
            self.endpoints.setText(", ".join(self.bridge.config["peers"]))
            self.message.clear()
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "Missions", str(exc))
        self.refresh()

    def local_addresses(self):
        runtime = self.bridge.runtime
        if runtime.bind_host not in {"::", "0.0.0.0"}:
            hosts = [runtime.bind_host]
        else:
            hosts = [ip.ip for adapter in ifaddr.get_adapters() for ip in adapter.ips
                     if isinstance(ip.ip, str) and not ipaddress.ip_address(ip.ip).is_loopback]
        return list(dict.fromkeys(f"http://[{host}]:{runtime.port}" if ":" in host
                                  else f"http://{host}:{runtime.port}" for host in hosts))[:16]

    def copy_mission_code(self):
        QApplication.clipboard().setText(self.code.text())
        self.copy_code.setText("Code copied")

    def copy_invite(self):
        addresses = self.local_addresses()
        if not addresses:
            QMessageBox.warning(self, "Missions", "Connect Base to the station network first.")
            return
        runtime = self.bridge.runtime
        QApplication.clipboard().setText(make_invite(runtime.mission_id, runtime.node_id, addresses))
        self.copy.setText("Link copied")

    def clear_invite(self):
        field = self.sender()
        if field.text():
            other = self.invite if field is self.join_code else self.join_code
            other.clear()
        self.invited = None
        self.message.clear()
        self.refresh_missions()

    def find_invite(self):
        value = self.invite.text().strip()
        if CODE_PATTERN.fullmatch(value):
            self.invite.setText(value.upper())
            self.refresh_missions()
            return
        try:
            mission, publisher, addresses = read_invite(value)
            self.invited = (mission, publisher)
            for address in addresses:
                self.bridge.runtime.add_endpoint(address)
        except ValueError:
            self.invited = None
            self.message.setText("Enter eight letters or digits, or paste the full invite link from Base.")
        self.refresh_missions()

    def matching_missions(self, publications):
        value = self.join_code.text() or self.invite.text().strip()
        if not value:
            return publications
        if self.invited:
            matches = {key: peer for key, peer in publications.items() if key == self.invited}
        elif CODE_PATTERN.fullmatch(value):
            matches = {key: peer for key, peer in publications.items() if mission_code(*key) == value.upper()}
            if len(matches) > 1:
                self.message.setText("Multiple missions share this code. Paste the full invite link from Base.")
                return {}
        else:
            return {}
        if matches:
            self.message.setText("Mission found. Select Join mission.")
        elif self.invited:
            self.message.setText("Looking for the invited Base. Check that it is publishing and reachable on this LAN.")
        else:
            self.message.setText("Looking for this code on the LAN. If discovery is blocked, paste the Base invite link.")
        return matches

    def join_mission(self):
        key = self.nearby.currentData()
        if key and tuple(key) in self.matching_missions(self.bridge.published_missions()):
            self.run_action(lambda: self.bridge.join_publication(tuple(key)))
        else:
            self.refresh_missions()

    def refresh_missions(self):
        bridge = self.bridge
        runtime, config = bridge.runtime, bridge.config
        self.code_count.setText(f"{len(self.join_code.text())} / 8")
        active = bool(runtime.mission_id)
        self.mission_card.setVisible(active)
        if active:
            self.mission_card.refresh(bridge.mission_name, bridge.connected_computers())
        owner = bool(runtime.published_title)
        base = bridge.window.profile.station == "base"
        live = bridge.controller.mode == "LIVE"
        self.create_row.setVisible(base and live and not active)
        recent = config.get("recent_mission", {})
        self.reopen.setVisible(recent.get("publisher") == runtime.node_id
                               and recent.get("vehicle") == bridge.window.profile.vehicle)
        self.reopen.setText(f"Reopen {recent.get('title', '')}")
        self.browse.setVisible(live and not active)
        publisher = runtime.node_id if owner else config.get("mission_publisher")
        code = mission_code(runtime.mission_id, publisher) if active and publisher else ""
        if self.code.text() != code:
            self.code.setText(code)
            self.copy_code.setText("Copy code")
            self.copy.setText("Copy link")
        self.code.setVisible(bool(code))
        self.copy_code.setVisible(bool(code))
        self.copy_code.setEnabled(runtime.state == "LISTENING")
        self.copy.setVisible(owner)
        self.copy.setEnabled(runtime.state == "LISTENING")
        self.leave.setVisible(active)
        publications = bridge.published_missions()
        if active:
            if owner:
                status = "Publishing" if runtime.state == "LISTENING" else runtime.state.title()
            elif config.get("mission_publisher"):
                peer = publications.get((runtime.mission_id, config["mission_publisher"]), {})
                status = "Connected to Base" if peer.get("synchronized") else "Waiting for Base"
            else:
                status = config.get("receive_source_mode", "live").title()
            self.membership.setText(status)
            self.invited = None
            self.join_code.clear()
            self.invite.clear()
            return
        self.membership.setText("Choose a mission" if live else "Switch to Live to join a Base mission")
        candidates = self.matching_missions(publications)
        options = []
        for key, peer in sorted(candidates.items(), key=lambda kv: (kv[1]["info"]["published_mission_title"], kv[0])):
            info = peer["info"]
            title = info["published_mission_title"]
            suffix = f" · {mission_code(*key)}"
            again = " · Last joined" if recent.get("id") == key[0] and recent.get("publisher") == key[1] else ""
            options.append((f"{title}{suffix} · {info['vehicle_mode'].title()} · Base {info['role']}{again}", key))
        selected = self.nearby.currentData()
        if options != [(self.nearby.itemText(i), self.nearby.itemData(i)) for i in range(self.nearby.count())]:
            self.nearby.clear()
            for label, key in options:
                self.nearby.addItem(label, key)
            self.nearby.setCurrentIndex(next((i for i, (_, k) in enumerate(options) if k == selected),
                                             0 if len(options) == 1 else -1))
        self.nearby.setPlaceholderText("Looking for Base missions…" if not options else "Select a mission")
        self.join.setEnabled(bool(self.nearby.currentData()))

    def apply(self):
        try:
            self.bridge.apply({**self.bridge.config,
                "network_bind_host": self.host.text().strip(), "network_port": self.port.value(),
                "network_discovery": self.discovery.isChecked(),
                "peers": [value.strip() for value in self.endpoints.text().split(",") if value.strip()]})
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "Station network", str(exc))
        self.refresh()

    def source_changed(self):
        self.bridge.select_source(self.source.currentData())

    def selected_peer(self):
        row = self.table.currentRow()
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def join_selected(self):
        peer = self.selected_peer()
        mission = (peer or {}).get("info", {}).get("mission_id")
        if (mission and self.bridge.window.profile.station == "base"
                and peer["info"].get("source_mode") in {"simulation", "replay"}):
            try:
                self.bridge.join_peer(peer)
                self.endpoints.setText(", ".join(self.bridge.config["peers"]))
            except (ValueError, OSError, RuntimeError) as exc:
                QMessageBox.warning(self, "Station network", str(exc))
            self.refresh()

    def show_details(self):
        peer = self.selected_peer()
        self.legacy_join.setEnabled(bool(peer and (peer.get("info") or {}).get("mission_id")
                                         and peer["info"].get("source_mode") in {"simulation", "replay"}))
        if peer:
            # Latest raw telemetry is retained in the archive, not duplicated in this small status view.
            details = {key: value for key, value in peer.items() if key != "latest"}
            self.details.setPlainText(json.dumps(details, indent=2))
        else:
            self.details.clear()

    def refresh(self):
        bridge = self.bridge
        self.refresh_missions()
        info = bridge.runtime.info()
        listener = (bridge.runtime.boot_id, bridge.runtime.bind_host, bridge.runtime.port)
        if self._listener != listener:
            self._listener = listener
            self.addresses = self.local_addresses()
            if not self.port.hasFocus():
                self.port.setValue(bridge.runtime.port)
        self.status.setText(f"{bridge.window.profile.station_label} · {bridge.window.profile.role.title()}\n"
            f"{bridge.summary()}\nThis computer: "
            + ", ".join(self.addresses)
            + f" · Node {info['node_id']}")
        selected = (self.selected_peer() or {}).get("endpoint")
        self._rows = bridge.peers
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for row, peer in enumerate(self._rows):
            identity = peer.get("info") or {}
            station = identity.get("station", "?")
            title = "Base" if station == "launch" else station.upper()
            role = identity.get("role", "?")
            ages = [p["sample_age_ms_lower_bound"] for p in peer.get("latest", []) if p.get("sample_age_ms_lower_bound") is not None]
            mode = identity.get("source_mode", "live").upper()
            phase = (peer.get("status") or {}).get("application", {}).get("state", "")
            mission = identity.get("mission_id")
            mission_label = f"{mission[:8]}…" if mission else "—"
            if identity.get("published_mission_title"):
                mission_label = mission_code(mission, identity["node_id"])
            elif mission and mission == bridge.runtime.mission_id and bridge.config.get("mission_publisher"):
                mission_label = mission_code(mission, bridge.config["mission_publisher"])
            values = [f"{title} / {role} · {mode}", peer["state"] + (f" · {phase}" if mode == "SIMULATION" else ""), mission_label,
                      f"{peer['rtt_ms']:.1f}" if peer.get("rtt_ms") is not None else "—",
                      f"{min(ages):.0f}" if ages else "—", peer.get("error") or peer["endpoint"]]
            for column, value in enumerate(values):
                item = set_cell(self.table, row, column, value)
                item.setToolTip(peer.get("error") or str(identity))
        if selected is not None:
            index = next((i for i, peer in enumerate(self._rows) if peer["endpoint"] == selected), -1)
            self.table.setCurrentCell(index, 0)
        self.table.blockSignals(False)
        refresh_source_selector(self.source, bridge)
        self.source.setEnabled(bridge.window.profile.role == "telemetry")
        archive = bridge.runtime.archive_status
        self.archive.setText(f"Observation archive: {archive.get('error') or archive.get('path') or 'starting'}"
                             f" · dropped {archive.get('dropped', 0)} · network queue losses {bridge.runtime.ingress_dropped}")
        self.show_details()
