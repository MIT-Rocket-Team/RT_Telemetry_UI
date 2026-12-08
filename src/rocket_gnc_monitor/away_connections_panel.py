"""Base dashboard for independent LTU-XR, application and rocket measurements."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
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
    def __init__(self, health=None, parent=None):
        super().__init__(parent)
        self.setObjectName("transparent")
        self.health = health if health is not None else AwayConnectionHealth()
        self.tiles = {}
        self.radios = {}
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
        self.radio_button.clicked.connect(self.configure_radios)
        footer.addWidget(self.radio_button)
        outer.addLayout(footer)
        self.refresh()

    def configure_radios(self):
        dialog = RadioDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def connect_radio(self, station, address, username, password):
        tile = self.tiles[station]
        if not username or not password:
            raise ValueError("Enter username and password")
        if any(other != station and radio.address == address for other, radio in self.radios.items()):
            raise ValueError("Address in use")
        radio = RadioPoller(address, username, password, self)
        self.disconnect_radio(station)
        self.radios[station] = radio
        radio.changed.connect(lambda: tile.set_radio(radio.status, radio.reading))
        tile.set_radio(radio.status, None)
        radio.start()

    def disconnect_radio(self, station):
        radio = self.radios.pop(station, None)
        if radio is not None:
            radio.stop()
            radio.deleteLater()
        self.tiles[station].set_radio("Unconfigured", None)

    def shutdown(self):
        for station in list(self.radios):
            self.disconnect_radio(station)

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


class RadioDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setWindowTitle("LTU-XR radios")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Connect one end of each bridge. Credentials last only for this session."))
        grid = QGridLayout()
        layout.addLayout(grid)
        for column, title in enumerate(("Station", "Radio IPv4", "Username", "Password", "Link")):
            grid.addWidget(QLabel(title), 0, column)
        self.rows = {}
        for row, station in enumerate(AWAY_STATIONS, 1):
            radio = panel.radios.get(station)
            address = QLineEdit(radio.address if radio else "")
            address.setPlaceholderText("192.168.1.20" if row == 1 else "IPv4 address")
            username = QLineEdit(radio.username if radio else "")
            password = QLineEdit()
            password.setEchoMode(QLineEdit.EchoMode.Password)
            status = QLabel()
            status.setMinimumWidth(112)
            action = QPushButton()
            action.setAutoDefault(False)
            action.clicked.connect(lambda checked=False, key=station: self.toggle(key))
            self.rows[station] = (address, username, password, status, action)
            for column, widget in enumerate((QLabel(f"GS{row}"), *self.rows[station])):
                grid.addWidget(widget, row, column)
            self.update_row(station)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_row(self, station):
        radio = self.panel.radios.get(station)
        address, username, password, status, action = self.rows[station]
        for field in (address, username, password):
            field.setEnabled(radio is None)
        action.setText("Disconnect" if radio else "Connect")
        status.setText(radio.status if radio else "—")
        if radio:
            radio.changed.connect(self.update_status)

    def update_status(self):
        for station, radio in self.panel.radios.items():
            self.rows[station][3].setText(radio.status)

    def toggle(self, station):
        address, username, password, status, _ = self.rows[station]
        if station in self.panel.radios:
            self.panel.disconnect_radio(station)
        else:
            try:
                self.panel.connect_radio(station, address.text().strip(), username.text().strip(), password.text())
            except ValueError as error:
                status.setText(str(error))
                return
            password.clear()
        self.update_row(station)
