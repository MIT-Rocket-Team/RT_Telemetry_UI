"""Base dashboard for independent LTU-XR, application and rocket measurements."""

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .away_connection_health import AWAY_STATIONS, AwayConnectionHealth
from .ltu import RadioPoller
from .ltu_keychain import DEFAULT_ADDRESSES, SLOTS, RadioKeychain, RadioProfile, radio_address
from .widgets import COLORS


def health_color(status):
    light = QColor(COLORS["panel"]).lightness() > 128
    return {
        "offline": "#737982" if light else "#939aa4",
        "good": "#187a43" if light else "#55d38b",
        "fair": "#a65a00" if light else "#f2aa4c",
        "bad": "#ba3339" if light else "#f16d73",
    }[status]


def milliseconds(value):
    if value is None:
        return "—"
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}"


def inverse(value):
    if value is None:
        return "—"
    return "∞" if value == 0 else f"{1 / value:.3g}"


def rate(value):
    if value is None:
        return "—"
    if 0 < value < 1:
        return f"{value * 1000:.3g} kbps"
    return f"{value:.3g} Mbps"


class StationConnectionTile(QWidget):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.title = title
        self.reading = None
        self.role_status = ""
        self.radio = None
        self.radio_status = "Unconfigured"
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def set_radio(self, status, radio):
        self.radio_status, self.radio = status, radio
        if self.reading is not None:
            self.set_reading(self.reading)

    def signal_text(self):
        value = self.radio.signal_dbm if self.radio else None
        return "— dBm" if value is None else f"{value:g} dBm"

    def set_reading(self, reading):
        self.reading = reading
        state = self.state_label()
        self.setAccessibleName(f"{self.title}: {state}")
        radio = self.radio
        details = (
            f"LTU-XR · {self.radio_status} · RSSI {self.signal_text()}\n"
            f"Used {rate(radio.used_mbps)} of {rate(radio.capacity_mbps)} capacity\n"
            f"Full scale {rate(radio.ideal_mbps or radio.capacity_mbps)}\n"
            if radio else f"LTU-XR · {self.radio_status}\n"
        )
        details += (f"Application RTT {milliseconds(reading.ping_ms)} ms\n"
                    f"Rocket sample age {milliseconds(reading.sample_age_ms)} ms")
        self.setAccessibleDescription(details)
        self.setToolTip(details + "\nGreen shows capacity, orange shows traffic in both directions.\n"
                        "GS signal is green at −65 dBm or stronger, orange down to −75 dBm, "
                        "red below −75 dBm and gray when unavailable.")
        self.update()

    def state_label(self):
        if self.reading.status == "bad" and self.reading.sample_age_ms is None:
            return "No samples"
        return {"offline": "App offline", "good": "Good", "fair": "Fair", "bad": "Stale"}[self.reading.status]

    def paintEvent(self, event):
        reading = self.reading
        if reading is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(COLORS["line"]), 1))
        p.setBrush(QColor(COLORS["panel"]))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 5, 5)

        def font(size, bold=False, fit_text="", available=0):
            f = QFont(self.font())
            f.setPixelSize(size)
            f.setBold(bold)
            if fit_text:
                width = QFontMetrics(f).horizontalAdvance(fit_text)
                if width > available:
                    f.setStretch(max(60, int(100 * available / width)))
            p.setFont(f)

        font(16, True)
        p.setPen(QColor(health_color(self.radio.signal_color if self.radio else "offline")))
        p.drawText(QPointF(9, 24), self.title)
        font(10, fit_text=self.state_label(), available=self.width() - 58)
        p.setPen(QColor(health_color(reading.status)))
        p.drawText(QRectF(49, 8, self.width() - 58, 20),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self.state_label())

        if self.role_status:
            font(8, fit_text=self.role_status, available=self.width() - 14)
            p.setPen(QColor(COLORS["muted"]))
            p.drawText(QRectF(7, 26, self.width() - 14, 14), Qt.AlignmentFlag.AlignCenter, self.role_status)
        top, bottom = 44, max(46, self.height() - 62)
        chart_height = bottom - top
        p.setPen(QPen(QColor(COLORS["line"]), .6))
        for fraction in (0, .5, 1):
            y = bottom - chart_height * fraction
            p.drawLine(QPointF(10, y), QPointF(self.width() - 10, y))
        half = (self.width() - 20) / 2
        capacity, used = self.radio.bar_fractions if self.radio else (0, 0)
        for index, (title, value, quality, shade, unit, detail) in enumerate((
            ("LTU-XR", reading.ping_ms, capacity, "good", "RTT", self.signal_text()),
            ("Rocket", reading.sample_age_ms, reading.rocket_quality, reading.status, "age",
             f"{inverse(reading.sample_age_ms)} ms⁻¹"),
        )):
            center = 10 + half * (index + .5)
            width = min(33, half * .6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(COLORS["raised"]))
            p.drawRect(QRectF(center - width / 2, top, width, chart_height))
            if quality > 0:
                p.setBrush(QColor(health_color(shade)))
                p.drawRect(QRectF(center - width / 2, bottom - chart_height * quality,
                                 width, chart_height * quality))
            if index == 0 and used > 0:
                # Preserve a visible traffic line even at idle management rates.
                height = min(chart_height * capacity, max(1.0, chart_height * used))
                p.setBrush(QColor(health_color("fair")))
                p.drawRect(QRectF(center - width / 2, bottom - height, width, height))
            centered = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            p.setPen(QColor(COLORS["text"]))
            font(10, True)
            p.drawText(QRectF(10 + half * index, bottom + 4, half, 16), centered, title)
            p.setPen(QColor(COLORS["muted"]))
            time_text = f"{milliseconds(value)} ms"
            if half >= 62:
                time_text += f" {unit}"
            font(9, fit_text=time_text, available=half - 3)
            p.drawText(QRectF(10 + half * index, bottom + 20, half, 15), centered, time_text)
            font(9, fit_text=detail, available=half - 3)
            p.drawText(QRectF(10 + half * index, bottom + 36, half, 15), centered, detail)


class AwayConnectionsPanel(QWidget):
    def __init__(self, health=None, parent=None, *, monitor=None):
        super().__init__(parent)
        self.setObjectName("transparent")
        self.health = health if health is not None else AwayConnectionHealth()
        self.tiles = {}
        self.radio_monitor = monitor or RadioMonitor(self)
        self.radios = self.radio_monitor.radios
        self.radio_monitor.changed.connect(self.update_radio)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)
        grid = QGridLayout()
        grid.setSpacing(6)
        for index, station in enumerate(AWAY_STATIONS):
            tile = self.tiles[station] = StationConnectionTile(f"GS{index + 1}")
            grid.addWidget(tile, index // 2, index % 2)
        for i in range(2):
            grid.setRowStretch(i, 1)
            grid.setColumnStretch(i, 1)
        outer.addLayout(grid, 1)
        self.status = QLabel("Awaiting station data")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        self.radio_button = QPushButton("Radios…")
        self.radio_button.setToolTip("Connect LTU-XR radios for GS1–GS4")
        self.radio_button.clicked.connect(self.radio_monitor.show_dialog)
        footer.addWidget(self.radio_button)
        outer.addLayout(footer)
        self.refresh()

    def update_radio(self):
        for key, tile in self.tiles.items():
            tile.set_radio(*self.radio_monitor.link(key))

    def shutdown(self):
        self.radio_monitor.shutdown()

    def observe_link(self, station, *, online, ping_ms=None):
        self.health.observe_link(station, online=online, ping_ms=ping_ms)
        self.refresh()

    def observe_rocket(self, station, *, sample_age_ms):
        self.health.observe_rocket(station, sample_age_ms=sample_age_ms)
        self.refresh()

    def refresh(self):
        online = 0
        for station, tile in self.tiles.items():
            reading = self.health.view(station)
            tile.set_reading(reading)
            online += reading.online
        self.status.setText(f"{online} / 4 stations online" if online else "Awaiting station data")


class RadioMonitor(QObject):
    """One credential per workspace. Each address has its own TLS identity and polling loop."""

    changed = Signal()

    def __init__(self, owner):
        super().__init__(owner)
        self.radios = {}
        self.dialog = None
        self.keychain = RadioKeychain(self)
        self.addresses = DEFAULT_ADDRESSES.copy()
        self.username = self._password = ""
        self.pins = {}
        self.saved = None
        self.errors = {}
        self.notice = ""

    def restore_logins(self):
        if not self.keychain.available:
            return

        def loaded(ok, profile):
            if not ok:
                self.notice = "Could not load the saved login."
            elif profile:
                self.saved = profile
                if not self.radios and not self.username:
                    self.apply_profile(profile)
            self.changed.emit()
        self.keychain.run("load", loaded)

    def apply_profile(self, profile):
        self.disconnect_all()
        self.addresses = profile.addresses.copy()
        self.username, self._password = profile.username, profile.password
        self.pins = profile.pins.copy()
        self.errors.clear()
        for key, address in self.addresses.items():
            if address in self.pins:
                self.connect_radio(key)
        self.changed.emit()

    @property
    def profile(self):
        pins = {ip: self.pins[ip] for ip in self.addresses.values() if ip in self.pins}
        if self.username and self._password and pins:
            return RadioProfile(self.username, self._password, self.addresses.copy(), pins)
        return None

    def save_profile(self, *, forget=False):
        profile = None if forget else self.profile
        if self.keychain.pending or not (self.saved if forget else profile):
            return

        def completed(ok, _):
            if not ok:
                self.notice = "Credential store unavailable."
            else:
                self.saved = profile
                self.notice = ""
                if forget:
                    self.clear_session()
            self.changed.emit()
        self.keychain.run("forget" if forget else "save", completed, profile)
        self.changed.emit()

    def clear_session(self):
        self.disconnect_all()
        self.username = self._password = ""
        self.pins.clear()
        self.errors.clear()
        self.changed.emit()

    def show_dialog(self):
        if self.dialog is None:
            self.dialog = RadioDialog(self.parent())
        self.dialog.showNormal()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def configure(self, addresses, username, password):
        validated = {key: radio_address(addresses[key]) for key in SLOTS}
        if len(set(validated.values())) != len(SLOTS):
            raise ValueError("Use a different IPv4 address for each radio.")
        if not password and username == self.username:
            password = self._password
        if not username or not password:
            raise ValueError("Enter the shared username and password.")
        if (username, password) != (self.username, self._password):
            self.disconnect_all()
            self.username, self._password = username, password
        for key, ip in validated.items():
            if self.addresses[key] != ip:
                self.disconnect_radio(key)
                self.errors.pop(key, None)
        self.addresses = validated
        self.notice = ""

    def connect_radio(self, station):
        if station in self.radios:
            return
        if not self.username or not self._password:
            raise ValueError("Enter credentials")
        address = self.addresses[station]
        radio = RadioPoller(address, self.username, self._password, self, fingerprint=self.pins.get(address))
        self.errors.pop(station, None)
        self.radios[station] = radio
        radio.changed.connect(lambda: self._radio_changed(station))
        self.changed.emit()
        radio.start()

    def _radio_changed(self, station):
        radio = self.radios[station]
        if radio.status in ("Login failed", "TLS error", "Certificate changed"):
            self.errors[station] = radio.status
            self.disconnect_radio(station)
            return
        if radio.verified_pin:
            self.pins[radio.address] = radio.verified_pin
        self.changed.emit()

    def link(self, station):
        """Prefer the GS receiver. Fall back only to an unambiguous Base report for this GS."""
        direct, base = self.radios.get(station), self.radios.get("base")
        if direct and direct.reading:
            if direct.peer and direct.peer.address and direct.peer.address != self.addresses["base"]:
                return "Unexpected peer", None
            return direct.status, direct.reading
        if base:
            matches = [reading for peer, reading in base.links if peer.address == self.addresses[station]]
            if len(matches) == 1:
                return "Via Base", matches[0]
        return self.errors.get(station, direct.status if direct else "Disconnected"), None

    def disconnect_radio(self, station):
        radio = self.radios.pop(station, None)
        if radio is not None:
            radio.stop()
            radio.deleteLater()
            self.changed.emit()

    def disconnect_all(self):
        for station in list(self.radios):
            self.disconnect_radio(station)

    def shutdown(self):
        self.keychain.stop()
        if self.dialog:
            self.dialog.close()
        self.saved = None
        self.clear_session()


def _endpoint_label():
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setMinimumWidth(180)
    return label


def _endpoint_text(endpoint, managed, mine):
    address = endpoint.address or "IP unknown"
    signal = f"{endpoint.signal_dbm:g} dBm" if endpoint.signal_dbm is not None else "— dBm"
    title = "Polling" if managed else "Peer"
    label = " · MY END" if mine else ""
    return f"{title} · {endpoint.role}{label}\n{address}   {signal}\n{endpoint.mac or 'MAC unknown'}"


class RadioPath(QWidget):
    """The managed endpoint is known. Physical proximity needs an operator label."""
    def __init__(self, name):
        super().__init__()
        self.setObjectName("transparent")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.managed = _endpoint_label()
        self.peer = _endpoint_label()
        self.metrics = QLabel()
        self.metrics.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.metrics.setMinimumWidth(150)
        self.side = QComboBox()
        self.side.setAccessibleName(f"{name} physical end of bridge")
        self.side.setToolTip("Mark the end on your side of the bridge. The radio cannot detect this from its IP address.")
        self.side.addItem("My end unknown", "")
        self.side.setMinimumWidth(144)
        self.side.currentIndexChanged.connect(self.render)
        self.radio = None
        self.pair = None
        row.addWidget(self.managed, 1)
        row.addWidget(self.metrics)
        row.addWidget(self.peer, 1)
        row.addWidget(self.side)

    def update_radio(self, radio):
        self.radio = radio
        pair = (radio.managed, radio.peer) if radio else (None, None)
        # A changed or expired association must never inherit the previous physical label.
        identity = tuple((end.mac, end.address) if end else None for end in pair)
        if self.pair != identity:
            self.pair = identity
            self.side.blockSignals(True)
            self.side.clear()
            self.side.addItem("My end unknown", "")
            if all(end and end.mac for end in pair) and pair[0].mac != pair[1].mac:
                for end in pair:
                    self.side.addItem(end.address or end.mac, end.mac)
            self.side.setEnabled(self.side.count() > 1)
            self.side.blockSignals(False)
        self.render()

    def render(self):
        radio = self.radio
        mine = self.side.currentData()
        for label, end in ((self.managed, radio.managed if radio else None),
                           (self.peer, radio.peer if radio else None)):
            marked = bool(end and mine and end.mac == mine)
            text = _endpoint_text(end, label is self.managed, marked) if end else "—"
            if label is self.managed and radio and not end:
                text = f"Management IP\n{radio.address}"
            label.setText(text)
            label.setToolTip(end.model if end else "")
            label.setStyleSheet(f"color: {health_color('good')}; font-weight: bold;" if marked else "")
        if radio and len(radio.links) > 1:
            self.metrics.setText(f"{len(radio.links)} peers")
            self.peer.setText("\\n".join(f"{p.address or p.mac}   {r.signal_dbm:g} dBm"
                                         if r.signal_dbm is not None else p.address or p.mac or "Unknown"
                                         for p, r in radio.links))
            return
        reading = radio.reading if radio else None
        if reading:
            self.metrics.setText(f"←──────→\n{rate(reading.capacity_mbps)} capacity\n{rate(reading.used_mbps)} used")
        else:
            self.metrics.setText("No active link" if radio and radio.managed else "—")


class RadioDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.monitor = owner.radio_monitor
        self.setWindowTitle("LTU-XR status")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        header = QHBoxLayout()
        title = QLabel("LTU-XR bridges")
        title.setObjectName("heading")
        header.addWidget(title)
        header.addStretch()
        self.summary = QLabel()
        self.summary.setObjectName("section")
        header.addWidget(self.summary)
        layout.addLayout(header)

        def button(text, callback):
            control = QPushButton(text)
            control.setAutoDefault(False)
            control.clicked.connect(callback)
            return control

        account = QHBoxLayout()
        account.addWidget(QLabel("Shared login"))
        self.username = QLineEdit()
        self.username.setPlaceholderText("Username")
        self.username.setAccessibleName("Shared radio username")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAccessibleName("Shared radio password")
        self.connect_all = button("Connect all", lambda: self.connect_slots(SLOTS))
        self.disconnect_all = button("Disconnect all", self.monitor.disconnect_all)
        self.remember = button("Remember", lambda: self.monitor.save_profile())
        self.forget = button("Forget", lambda: self.monitor.save_profile(forget=True))
        self.password.returnPressed.connect(self.connect_all.click)
        for widget in (self.username, self.password, self.connect_all, self.disconnect_all,
                       self.remember, self.forget):
            account.addWidget(widget)
        layout.addLayout(account)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        layout.addWidget(self.note)
        self.rows, self.paths, self.trust, self.fingerprints = {}, {}, {}, {}
        for index, station in enumerate(SLOTS):
            name = f"GS{index}" if index else "Base"
            card = QFrame()
            card.setObjectName("card")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(9)
            heading = QVBoxLayout()
            tag = QLabel(name)
            tag.setObjectName("section")
            heading.addWidget(tag)
            status = QLabel()
            status.setMinimumWidth(120)
            heading.addWidget(status)
            row.addLayout(heading)
            address = QLineEdit()
            address.setPlaceholderText(DEFAULT_ADDRESSES[station])
            address.setAccessibleName(f"{name} management IPv4 address")
            address.setText(self.monitor.addresses[station])
            row.addWidget(address, 1)
            path = self.paths[station] = RadioPath(name)
            row.addWidget(path, 1)
            fingerprint = self.fingerprints[station] = _endpoint_label()
            row.addWidget(fingerprint, 1)
            trust = self.trust[station] = button("Trust radio", lambda checked=False, key=station: self.approve(key))
            row.addWidget(trust)
            action = button("Connect", lambda checked=False, key=station: self.toggle(key))
            action.setMinimumWidth(102)
            address.returnPressed.connect(action.click)
            row.addWidget(action)
            self.rows[station] = address, status, action
            layout.addWidget(card)
        self.monitor.changed.connect(self.refresh)
        footer = QHBoxLayout()
        help_text = QLabel("Verify the SHA-256 fingerprint on first connection. “My end” marks your physical location manually.")
        help_text.setObjectName("muted")
        help_text.setWordWrap(True)
        footer.addWidget(help_text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self.resize(1030, 520)
        self.refresh()

    def refresh(self):
        monitor = self.monitor
        pending = bool(monitor.keychain.pending)
        if not self.username.isModified():
            self.username.setText(monitor.username)
        self.password.setPlaceholderText("Login in use" if monitor._password else "Password")
        self.connect_all.setEnabled(not pending)
        self.disconnect_all.setEnabled(bool(monitor.radios))
        self.remember.setVisible(monitor.keychain.available and bool(monitor.profile))
        self.remember.setEnabled(not pending and monitor.profile != monitor.saved)
        self.remember.setText("Saved" if monitor.saved and monitor.saved == monitor.profile
                              else "Save changes" if monitor.saved else "Remember")
        self.forget.setVisible(bool(monitor.saved))
        self.forget.setEnabled(not pending)
        self.forget.setToolTip("Disconnect all radios and remove the shared login from this computer")
        hint = ("Remember saves one login and the verified radio identities on this computer."
                if monitor.keychain.available else "This login lasts for the current session.")
        self.note.setText(monitor.notice or ("Use one account for all five radios. " + hint))
        for key, (address, status, action) in self.rows.items():
            radio = monitor.radios.get(key)
            if radio or not address.isModified():
                address.setText(monitor.addresses[key])
            address.setVisible(radio is None)
            path = self.paths[key]
            verifying = bool(radio and radio.pending_pin)
            path.setVisible(radio is not None and not verifying)
            path.update_radio(radio)
            self.trust[key].setVisible(verifying)
            self.fingerprints[key].setVisible(verifying)
            if verifying:
                pin = radio.pending_pin
                self.fingerprints[key].setText(f"{radio.address}   ·   SHA-256\n{pin[:47]}\n{pin[48:]}")
            action.setEnabled(not pending)
            action.setText("Disconnect" if radio else "Connect")
            error = monitor.errors.get(key)
            state = radio.status if radio else "Disconnected"
            shade = "good" if radio and radio.links else "fair" if radio else "offline"
            if key != "base":
                link, reading = monitor.link(key)
                if link == "Unexpected peer":
                    error = link
                elif link == "Via Base" and not verifying:
                    state = f"Via Base · {reading.signal_dbm:g} dBm" if reading.signal_dbm is not None else link
                    shade = "good"
            status.setText(error or state)
            status.setStyleSheet(f"color: {health_color('bad' if error else shade)};")
        links = sum(monitor.link(key)[1] is not None for key in AWAY_STATIONS)
        devices = {end.mac for r in monitor.radios.values()
                   for end in [r.managed, *(p for p, _ in r.links)] if end and end.mac}
        summary = f"{links} / 4 links up"
        if devices:
            summary += f"   ·   {len(devices)} radio{'s' if len(devices) != 1 else ''} identified"
        self.summary.setText(summary)

    def approve(self, station):
        radio = self.monitor.radios.get(station)
        if radio:
            radio.trust()

    def connect_slots(self, keys):
        try:
            addresses = {key: row[0].text().strip() for key, row in self.rows.items()}
            self.monitor.configure(addresses, self.username.text().strip(), self.password.text())
            self.password.clear()
            self.username.setModified(False)
            for key in keys:
                self.monitor.connect_radio(key)
        except ValueError as error:
            self.monitor.notice = str(error)
        self.refresh()

    def toggle(self, station):
        if station in self.monitor.radios:
            self.monitor.disconnect_radio(station)
        else:
            self.connect_slots([station])

    def done(self, result):
        self.password.clear()
        super().done(result)
