"""Launch, away and video workspaces over one instrument owner.

The v0 widgets remain the single source of control callbacks and telemetry state.
Only their presentation changes: no second Controller, duplicate serial worker,
or separate command implementation is introduced here.
"""

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QComboBox,
    QWidget,
    QFrame,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QTableWidget,
    QSizePolicy,
    QHeaderView,
    QFileDialog,
    QTabWidget,
    QScrollArea,
)

from .ui import MainWindow as InstrumentWindow, button, label
from .widgets import COLORS, ComboBox
from .flight_view import Flight3DDialog
from .display_units import DisplayUnits
from .media import WIDTH, HEIGHT, camera_devices
from .domain import finite
from .table_cells import set_cell
from .station_profile import StationProfile, profile_for_layout
from .site_presets import mission_for_station
from .rocket_state_badge import RocketStateBadge


COMPACT_STYLE = """
QWidget { font-size: 11px; }
QLabel#heading { font-size: 20px; }
QLabel#section { font-size: 12px; font-weight: 600; }
QLabel#eyebrow { font-size: 10px; letter-spacing: 1px; }
QLabel#metric { font-size: 24px; }
QPushButton { padding: 4px 7px; border-radius: 4px; }
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox { padding: 3px 5px; }
QHeaderView::section { padding: 3px 2px; font-size: 10px; }
QTableWidget::item { padding: 1px 3px; }
QFrame#card { border-radius: 7px; }
QCheckBox { spacing: 4px; }
QCheckBox::indicator { width: 12px; height: 12px; }
"""


def row(*widgets, stretch=False):
    layout = QHBoxLayout()
    layout.setSpacing(5)
    for widget in widgets:
        layout.addWidget(widget)
        widget.show()
    if stretch:
        layout.addStretch()
    return layout


class EmbeddedFlightView(Flight3DDialog):
    """Keep the mandatory flight panel visible when Escape bubbles from a child."""

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            return
        super().keyPressEvent(event)


class StationDisplay(QMainWindow):
    """A closable companion display sharing the primary window's controller."""

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Window)
        self.owner = owner
        self.controller = owner.controller
        self.setWindowTitle(f"{owner.profile.window_title} · Systems")
        self.setWindowIcon(owner.windowIcon())
        self.resize(1920, 1020)
        self.setMinimumSize(1280, 800)

    def closeEvent(self, event):
        event.accept()


class StationWindow(InstrumentWindow):
    def __init__(self, data_dir, station=None, auto_place=True, profile=None, network_config=None, controller_factory=None):
        self.workspace_ready = False
        self.closing = False
        self.auto_place = auto_place
        self.station_mode = "base"
        self.station_path = Path(data_dir) / "station-layout.json"
        if profile is not None:
            station = profile.layout
        elif station is None:
            try:
                station = json.loads(self.station_path.read_text()).get("station", "base")
            except (OSError, ValueError, AttributeError):
                station = "base"
        if profile is None and station in ("launch-v2", "launch_v2"):
            profile = StationProfile(display_mode="launch_v2")
            station = profile.layout
        self.profile_locked = profile is not None
        self.profile = profile or StationProfile(
            station="away1" if station in ("away", "video") else "base",
            role="video" if station == "video" else "telemetry",
        )
        self.video_wall = None
        self.away_flight_dialog = None
        self.base_tabs = None
        self.base_grids = {}
        self.base_route = None
        self.telemetry_source = None
        self.launch_station = self.profile_locked and self.profile.station == "base"
        self.main_base = self.launch_station and self.profile.layout == "base"
        self.canard_panel = None
        self.launch_links = None
        self.launch_uplink = None
        self.wifi_panel = None
        self.station_network = None
        self.broadcast = None
        super().__init__(data_dir, video_channels=self.profile.local_channels,
                         video_labels={key: self.profile.channel_labels[key] for key in self.profile.local_channels},
                         board_layout=("launch" if self.launch_station
                                       else "away") if self.profile_locked else "legacy",
                         vehicle=self.profile.vehicle,
                         initial_mission=mission_for_station(self.profile) if self.profile_locked else None,
                         **({"controller_factory": controller_factory} if controller_factory else {}))
        self.setWindowTitle(self.profile.window_title)
        self.setMinimumSize(1280, 800)
        self.resize(1920, 1020)
        # Keep old containers alive: their child widgets and signals are reused.
        self.instrument_storage = self.takeCentralWidget()
        self.instrument_storage.setParent(self)
        self.instrument_storage.hide()
        self.cards = {}
        self.companion = StationDisplay(self)
        self.companion.setStyleSheet(self.styleSheet() + COMPACT_STYLE)
        self.build_workspace()
        # One QAction can be installed on two windows without duplicate bindings.
        for action in (*self.legacy_actions.values(), *self.flight_actions.values()):
            self.companion.addAction(action)
        self.companion.addAction(self.settings_action)
        self.companion.addAction(self.close_window_action)
        self.companion.addAction(self.quit_action)
        self.workspace_ready = True
        self.set_daylight(self.controller.settings.daylight, persist=False)
        self.refresh_actuators()
        self.set_station_mode(station if station in ("base", "away", "video", "launch_v2") else "base", persist=False)
        self.last_ui = 0
        self.refresh()
        QApplication.instance().screenAdded.connect(self.screens_changed)
        QApplication.instance().screenRemoved.connect(self.screens_changed)
        if network_config is not None:
            from .network_bridge import StationNetworkBridge
            self.station_network = StationNetworkBridge(self, network_config)
            self.station_network.changed.connect(self.refresh_network_status)
        self.refresh_network_status()

        if self.controller.mode != 'SIMULATION':
            mission_menu = self.menuBar().addMenu('Mission Simulation')
            mission_menu.addAction('Prepare OpenRocket connection…', self.prepare_mission_connection)

    def open_broadcast(self):
        if self.broadcast is None:
            from .broadcast import BroadcastController
            self.broadcast = BroadcastController(self)
        self.broadcast.open_panel()

    def prepare_mission_connection(self):
        self.guard(self._prepare_mission_connection)

    def _prepare_mission_connection(self):
        from .mission_attach import MissionLobby
        if not getattr(self, 'mission_lobby', None) or not self.mission_lobby.isVisible():
            self.mission_lobby = MissionLobby(self)
        self.mission_lobby.show()
        self.mission_lobby.raise_()

    def ensure_station_network(self):
        if self.station_network is None:
            from .network_bridge import StationNetworkBridge, network_configuration
            self.station_network = StationNetworkBridge(self, network_configuration(self.controller.data_dir))
            self.station_network.changed.connect(self.refresh_network_status)

    def open_station_network(self):
        self.ensure_station_network()
        from .network_ui import StationNetworkDialog
        dialog = StationNetworkDialog(self.station_network, self)
        dialog.exec()

    def open_messages(self):
        from .station_messages import MessagesDialog
        self.ensure_station_network()
        if self.messages_dialog is None:
            self.messages_dialog = MessagesDialog(self.station_network, self)
        self.messages_dialog.refresh()
        self.messages_dialog.showNormal()
        self.messages_dialog.raise_()
        self.messages_dialog.activateWindow()
        self.messages_dialog.draft.setFocus()

    def refresh_network_status(self):
        if self.main_base:
            self.pointer_preview.refresh()
        elif self.profile.layout == "away":
            self.refresh_away_owner()
        if not self.station_network:
            self.workspace_network.setText("Missions…")
            return
        runtime = self.station_network.runtime
        if self.messages_dialog and self.messages_dialog.isVisible():
            self.messages_dialog.refresh()
        unread = self.station_network.messages.unread
        self.workspace_messages.setText(f"Messages · {unread}" if unread else "Messages")
        if bool(unread) != bool(self.workspace_messages.styleSheet()):
            self.workspace_messages.setStyleSheet("color: #091715; background: #79d4c8;" if unread else "")
        count = sum(p["state"] == "ONLINE" and not p.get("conflict") for p in self.station_network.peers)
        self.workspace_network.setText(f"Missions · {count}" if runtime.mission_id else "Missions…")
        self.workspace_network.setToolTip(self.station_network.summary())
        if self.telemetry_source is not None:
            from .network_ui import refresh_source_selector
            refresh_source_selector(self.telemetry_source, self.station_network)

    def select_telemetry_source(self):
        self.ensure_station_network()
        self.station_network.select_source(self.telemetry_source.currentData())
        self.last_ui = self.last_table = 0
        self.refresh()
        self.attitude.refresh()

    def card(self, key, title):
        panel = QFrame()
        panel.setObjectName("card")
        panel.setProperty("stationCard", key)
        panel.setMinimumSize(0, 0)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(5)
        layout.addWidget(label(title, "section"))
        self.cards[key] = panel
        return layout

    def attach(self, layout, widget, stretch=0):
        widget.setMinimumSize(0, 0)
        widget.setMaximumSize(16777215, 16777215)
        widget.setSizePolicy(
            QSizePolicy.Policy.Ignored if stretch else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Ignored if stretch else QSizePolicy.Policy.Preferred,
        )
        layout.addWidget(widget, stretch)
        widget.show()

    def build_workspace(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(12, 9, 12, 5)
        outer.setSpacing(6)
        self.station_selector = ComboBox()
        self.station_selector.addItem("Launch station · two displays", "base")
        self.station_selector.addItem("Away station · one display", "away")
        self.station_selector.addItem("Video station · two channels", "video")
        self.station_selector.setAccessibleName("Station workspace")
        self.station_selector.currentIndexChanged.connect(
            lambda: self.set_station_mode(self.station_selector.currentData())
        )
        self.workspace_title = label("ROCKET / v0a", "heading")
        heading = row(self.workspace_title, self.station_selector, self.mission_label)
        self.station_identity = label(
            f"{self.profile.station_label} · {self.profile.role.title()} · {self.profile.vehicle_label}"
            + (f" · {' / '.join(self.profile.telemetry_targets)}"
               if self.profile.role == "telemetry" and self.profile.vehicle == "iris" else ""),
            "eyebrow",
        )
        self.station_identity.setToolTip("Station and role are selected in the startup wizard.")
        heading.insertWidget(1, self.station_identity)
        self.station_identity.setVisible(self.profile_locked)
        self.station_selector.setVisible(not self.profile_locked)
        heading.addStretch()
        self.source_heading = label("DATA SOURCE", "eyebrow")
        heading.addWidget(self.source_heading)
        for widget in (self.mode, self.poll_button, self.record_button):
            heading.addWidget(widget)
            widget.show()
        self.workspace_settings = button("Settings…", self.open_settings)
        self.workspace_network = button("Missions…", self.open_station_network)
        self.messages_dialog = None
        self.workspace_messages = button("Messages", self.open_messages)
        heading.addWidget(self.workspace_network)
        heading.addWidget(self.workspace_messages)
        heading.addWidget(self.workspace_settings)
        if self.profile.station == 'base' and self.profile.role == 'video':
            self.broadcast_button = button('Broadcast…', self.open_broadcast)
            heading.addWidget(self.broadcast_button)
        outer.addLayout(heading)
        if self.launch_station:
            self.launch_network_notice = label("STATION NETWORK · Ethernet / PoE · LTU-XR links to GS1–GS4", "eyebrow")
            self.launch_network_notice.setWordWrap(True)
            outer.addWidget(self.launch_network_notice)
        elif self.profile_locked:
            from .wifi_panel import WifiPanel

            self.wifi_panel = WifiPanel(self.controller.data_dir, self)
            outer.addWidget(self.wifi_panel)
        self.usb_strip = QWidget()
        usb = QHBoxLayout(self.usb_strip)
        usb.setContentsMargins(0, 0, 0, 0)
        for role, title in self.controller.serial_labels.items():
            combo, connect, status = self.port_widgets[role]
            usb.addWidget(label(title, "section"))
            for w in (combo, self.refresh_buttons[role], connect, self.disconnect_buttons[role], status):
                usb.addWidget(w, 1 if w is combo else 0)
                w.show()
        if self.launch_station and self.profile.role == "telemetry":
            from .launch_uplink_panel import LaunchUplinkPanel

            self.launch_uplink = LaunchUplinkPanel(self.controller)
            usb.addWidget(self.launch_uplink)
        outer.addWidget(self.usb_strip)
        self.iris_links = None
        if self.profile_locked and self.profile.vehicle == "iris" and self.profile.role == "telemetry":
            from .iris_link_panel import IrisLinkPanel

            self.iris_links = IrisLinkPanel(self.controller, station=self.profile.station)
            outer.addWidget(self.iris_links)
        self.health = QLabel()
        self.health.setObjectName("eyebrow")
        outer.addWidget(self.health)
        self.metric_strip = QWidget()
        metric_strip = QHBoxLayout(self.metric_strip)
        metric_strip.setContentsMargins(0, 0, 0, 0)
        for key, title in (
            ("altitude", "ALTITUDE · m"),
            ("velocity", "VELOCITY · m/s"),
            ("flight", "FLIGHT TIME · s"),
            ("battery", "BATTERY · V"),
            ("rssi", "RADIO · dBm"),
            ("age", "SAMPLE AGE · s"),
        ):
            box = QFrame()
            box.setObjectName("card")
            line = QHBoxLayout(box)
            line.setContentsMargins(10, 4, 10, 4)
            title_label = label(title, "muted")
            line.addWidget(title_label)
            if key in ("altitude", "velocity"):
                self.metric_unit_labels[key] = (title_label, title.split(" · ")[0] + " · ")
            line.addStretch()
            line.addWidget(self.metrics[key])
            self.metrics[key].show()
            metric_strip.addWidget(box, 1)
        outer.addWidget(self.metric_strip)
        self.flight_board = QWidget()
        self.flight_grid = QGridLayout(self.flight_board)
        self.flight_grid.setContentsMargins(0, 0, 0, 0)
        self.flight_grid.setSpacing(7)
        outer.addWidget(self.flight_board, 1)
        self.video_replay_bar = QWidget()
        self.video_replay_layout = QVBoxLayout(self.video_replay_bar)
        self.video_replay_layout.setContentsMargins(0, 0, 0, 0)
        self.video_replay_layout.setSpacing(4)
        self.video_replay_status = label("Open a recorded flight or session to play its video.", "muted")
        self.video_replay_status.setMinimumWidth(0)
        self.video_replay_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.video_replay_layout.addLayout(
            row(
                button("Open flight…", self.open_flight),
                button("Open session…", self.open_session),
                self.video_replay_status,
            )
        )
        outer.addWidget(self.video_replay_bar)
        self.video_notice = label("", "muted")
        outer.addWidget(self.video_notice)
        self.attach(outer, self.banner)

        root2 = QWidget()
        self.companion.setCentralWidget(root2)
        secondary = QVBoxLayout(root2)
        secondary.setContentsMargins(12, 9, 12, 5)
        secondary.setSpacing(6)
        title = row(label("SYSTEMS / LAUNCH STATION" if self.launch_station else "SYSTEMS / GROUND STATION", "heading"))
        self.secondary_health = label("LIVE · Ground station disconnected", "eyebrow")
        title.addWidget(self.secondary_health, 1)
        title.addWidget(button("Arrange displays", self.arrange_displays))
        title.addWidget(button("Settings…", self.open_settings))
        self.rocket_state_badge = RocketStateBadge()
        title.addWidget(self.rocket_state_badge)
        secondary.addLayout(title)
        self.systems_board = QWidget()
        self.systems_grid = QGridLayout(self.systems_board)
        self.systems_grid.setContentsMargins(0, 0, 0, 0)
        self.systems_grid.setSpacing(7)
        secondary.addWidget(self.systems_board, 1)
        self.secondary_banner = label("", "muted")
        secondary.addWidget(self.secondary_banner)

        self.build_flight_cards()
        self.build_pointer_cards()
        self.build_system_cards()
        self.build_operations_cards()
        if self.profile.layout == "launch_v2":
            self.build_base_station_tabs(outer)
        elif self.main_base:
            self.build_main_base_workspace(outer, heading)
        self.rocket_panel.setParent(self.companion)
        self.rocket_panel.hide()
        for parent in (self, self.companion):
            for table in parent.findChildren(QTableWidget):
                table.setMinimumSize(0, 0)
                table.verticalHeader().setMinimumSectionSize(17)
                table.verticalHeader().setDefaultSectionSize(20)
                table.horizontalHeader().setMinimumSectionSize(28)
                table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        if self.canard_panel is not None:
            self.canard_panel.table.verticalHeader().setMinimumSectionSize(27)
            self.canard_panel.table.verticalHeader().setDefaultSectionSize(27)
            self.canard_panel.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            self.canard_panel.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        view_menu = next(a.menu() for a in self.menuBar().actions() if a.text() == "View")
        if self.launch_station:
            for key, action in self.legacy_actions.items():
                if key in {"pointer", "up", "down", "left", "right", "zero"}:
                    action.setVisible(False)
        if self.profile_locked and self.profile.role == "video":
            for action in view_menu.actions():
                if action.text() == "3D flight…":
                    action.setVisible(False)
            serial_menu = next(a.menu() for a in self.menuBar().actions() if a.text() in {"Serial controls", "Session controls"})
            serial_menu.setTitle("Video controls")
            for key, action in self.legacy_actions.items():
                if key != "log":
                    action.setVisible(False)
        view_menu.addAction("Arrange station displays", self.arrange_displays)
        view_menu.addAction("Missions…", self.open_station_network)
        mission_menu = next(a.menu() for a in self.menuBar().actions() if a.text() == "Mission")
        mission_menu.addAction("Messages…", self.open_messages)
        if self.profile.station == 'base' and self.profile.role == 'video':
            self.broadcast_action = view_menu.addAction("Broadcast controls…", self.open_broadcast)
            self.broadcast_action.setShortcut("Ctrl+Shift+B")
            self.broadcast_action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            self.addAction(self.broadcast_action)
        if self.main_base:
            self.configure_main_base_actions()
        if not self.profile_locked:
            view_menu.addAction("Launch station · two displays", lambda: self.set_station_mode("base"))
            view_menu.addAction("Away station · one display", lambda: self.set_station_mode("away"))
            view_menu.addAction("Video station", lambda: self.set_station_mode("video"))
        # Same menu actions remain usable from the second display on macOS.
        for menu_action in self.menuBar().actions():
            if menu_action.menu():
                self.companion.menuBar().addMenu(menu_action.menu())

    def build_main_base_workspace(self, outer, heading):
        """Main live desk: all instruments in one window, without navigation tabs."""
        from .canard_table import CanardTable
        from .plot_header import PlotHeader

        self.rocket_panel.configure_base_controls()
        while heading.count():
            item = heading.takeAt(0)
            if item.widget():
                item.widget().hide()
        controls = QVBoxLayout()
        controls.setSpacing(5)
        identity = row(self.workspace_title, self.station_identity, self.poll_button)
        identity.addStretch()
        controls.addLayout(identity)
        outer.removeWidget(self.usb_strip)
        if self.launch_uplink is not None:
            self.usb_strip.layout().removeWidget(self.launch_uplink)
            self.launch_uplink.setParent(self.instrument_storage)
            self.launch_uplink.hide()
        for combo, _, status in self.port_widgets.values():
            combo.setMinimumWidth(100)
            combo.setMaximumWidth(300)
            status.setMinimumWidth(0)
        for role, (_, connect, _) in self.port_widgets.items():
            for control in (connect, self.refresh_buttons[role], self.disconnect_buttons[role]):
                control.setMaximumWidth(90)
        self.usb_strip.layout().addStretch(1)
        controls.addWidget(self.usb_strip)
        heading.addLayout(controls, 1)
        heading.addWidget(self.workspace_network)
        self.workspace_network.show()
        heading.addWidget(self.workspace_messages)
        self.workspace_messages.show()
        heading.addWidget(self.workspace_settings)
        self.workspace_settings.show()
        heading.addWidget(self.rocket_state_badge)
        self.launch_network_notice.hide()
        if self.iris_links is not None:
            self.iris_links.hide()
        outer.removeWidget(self.health)
        self.health.setMinimumWidth(0)
        self.health.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.health.setWordWrap(False)
        from .network_bridge import BEST_CONNECTION
        from .network_ui import SOURCE_HELP
        self.telemetry_source = ComboBox()
        self.telemetry_source.setAccessibleName("Telemetry display source")
        self.telemetry_source.setToolTip(SOURCE_HELP)
        self.telemetry_source.setMaximumWidth(280)
        self.telemetry_source.addItem("Local telemetry board", None)
        self.telemetry_source.addItem("Best connection", BEST_CONNECTION)
        self.telemetry_source.currentIndexChanged.connect(self.select_telemetry_source)
        identity.addWidget(label("TELEMETRY SOURCE", "eyebrow"))
        identity.addWidget(self.telemetry_source)
        self.usb_strip.layout().addWidget(self.health, 1)

        # Replace only this mode's legacy table; other workspaces retain theirs.
        self.rocket_panel.servos.setParent(self.instrument_storage)
        self.rocket_panel.servos.hide()
        self.cards["servos"].layout().itemAt(0).widget().setText("CANARDS/TABS")
        self.canard_panel = CanardTable(self.controller, self.guard)
        self.attach(self.cards["servos"].layout(), self.canard_panel, 1)
        # Use the note's wrapped height at the actual column width.
        servos = self.cards["servos"]
        servos.setSizePolicy(servos.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored)
        self.attitude.source.setCurrentIndex(0)
        self.attitude.source.removeItem(self.attitude.source.findData("openrocket"))
        self.attitude.source.hide()
        self.altitude_reference.hide()
        plots = QHBoxLayout()
        plots.setSpacing(8)
        axes = ("X/roll", "Y/pitch", "Z/yaw")
        self.live_plot_headers = []
        for title, plot, entries in (
            ("ALTITUDE / m", self.altitude_plot, [("Telemetry", self.altitude_curve)]),
            ("ANGULAR RATE / °/s", self.rate_plot, list(zip(axes, self.rate_curves))),
            ("INTEGRATED ANGLES / °", self.angle_plot, list(zip(axes, self.angle_curves))),
        ):
            column = QVBoxLayout()
            header = PlotHeader(title, entries)
            self.live_plot_headers.append(header)
            column.addWidget(header)
            self.attach(column, plot, 1)
            plots.addLayout(column, 1)
        plot_card = self.card("live_plots", "LIVE FLIGHT / telemetry history")
        title = plot_card.takeAt(0).widget()
        heading = QHBoxLayout()
        heading.addWidget(title)
        heading.addStretch()
        self.clear_plots_button = button("Clear plots", self.clear_plots)
        self.clear_plots_button.setToolTip("Clear plot history across known telemetry sources. New samples continue; recordings and telemetry stay intact.")
        heading.addWidget(self.clear_plots_button)
        plot_card.addLayout(heading)
        plot_card.addLayout(plots, 1)
        for plot in (self.rate_plot, self.angle_plot):
            plot.plotItem.legend.hide()
        for pane in (self.details, self.log_view, self.timeline):
            pane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        diagnostics = self.cards["diagnostics"].layout()
        diagnostics.setSpacing(3)
        title = diagnostics.takeAt(0).widget()
        alerts = diagnostics.takeAt(0).layout()
        stats = diagnostics.takeAt(0).widget()
        panes = diagnostics.takeAt(0).layout()
        alert = alerts.takeAt(0).widget()
        acknowledge = alerts.takeAt(0).widget()
        alerts.setParent(None)
        alerts.deleteLater()
        title.setText("DIAGNOSTICS")
        summary = row(title, acknowledge)
        summary.setStretch(0, 1)
        diagnostics.addLayout(summary)
        for reading in (alert, stats):
            reading.setWordWrap(True)
            reading.setMinimumWidth(0)
            reading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            diagnostics.addWidget(reading)
        diagnostics.addLayout(panes, 1)
        from .pointer_panel import PointerPreview

        self.pointer_preview = PointerPreview(self)
        self.right_stack = QWidget()
        right = QVBoxLayout(self.right_stack)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(7)
        right.addWidget(self.cards["diagnostics"], 1)
        right.addWidget(self.pointer_preview, 1)
        panes.setSpacing(3)
        for pane in (self.details, self.log_view, self.timeline):
            pane.setMinimumHeight(32)

        # Remote station metrics have their own display adapter. The legacy
        # manual peer widget remains available in the other workspaces.
        from .away_connections_panel import AwayConnectionsPanel

        self.network_panel.setParent(self.instrument_storage)
        self.network_panel.hide()
        self.cards["network"].layout().itemAt(0).widget().setText("Away Station Connections")
        self.away_connections = AwayConnectionsPanel()
        self.attach(self.cards["network"].layout(), self.away_connections, 1)
        self.main_left_column = QWidget()
        left = QVBoxLayout(self.main_left_column)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(7)
        left.addWidget(self.cards["attitude"], 1)
        left.addWidget(self.cards["network"], 1)

        index = outer.indexOf(self.flight_board)
        outer.removeWidget(self.flight_board)
        self.main_scroll = QScrollArea()
        self.main_scroll.setWidgetResizable(True)
        self.main_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.main_scroll.setWidget(self.flight_board)
        outer.insertWidget(index, self.main_scroll, 1)

    def configure_main_base_actions(self):
        for action in (*self.flight_actions.values(), self.legacy_actions["log"]):
            action.setVisible(False)
            action.setEnabled(False)
        for menu_action in self.menuBar().actions():
            menu = menu_action.menu()
            if menu is None:
                continue
            for action in menu.actions():
                if action.text() in {"3D flight…", "Open session…", "Open mission…", "Save mission…"}:
                    action.setVisible(False)
                    action.setEnabled(False)
                elif action.text() == "Arrange station displays":
                    action.setText("Fit Base station window")

    def place_main_base_cards(self):
        self.companion.hide()
        self.flight_grid.addWidget(self.main_left_column, 0, 0, 4, 1)
        self.flight_grid.addWidget(self.right_stack, 3, 4)
        self.right_stack.show()
        self.cards["diagnostics"].show()
        for widget in (self.main_left_column, self.cards["attitude"], self.cards["network"]):
            widget.show()
        for args in (
            ("telemetry", 0, 1, 2, 1), ("gps", 2, 1),
            ("servos", 0, 2, 2, 1), ("power", 2, 2),
            ("commands", 0, 3), ("cells", 1, 3), ("bms", 2, 3, 1, 2),
            ("recovery", 0, 4, 2, 1),
            ("live_plots", 3, 1, 1, 3),
        ):
            self.place(self.flight_grid, *args)
        for i, weight in enumerate((20, 19, 21, 19, 21)):
            self.flight_grid.setColumnStretch(i, weight)
        for i, weight in enumerate((0, 0, 0, 1)):
            self.flight_grid.setRowStretch(i, weight)
        self.flight_grid.setRowMinimumHeight(3, 245)
        self.flight_3d_dialog.timer.stop()

    def build_base_station_tabs(self, outer):
        """Keep flight essentials in view; share the existing cards across tabs."""
        self.station_identity.setText(f"Launch v2 · Telemetry · {self.profile.vehicle_label}")
        self.mission_label.setMinimumWidth(0)
        self.mission_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.health.setWordWrap(True)
        self.launch_network_notice.hide()
        outer.removeWidget(self.usb_strip)
        connection = self.card("connection", "LOCAL TELEMETRY / connection & uplink")
        self.attach(connection, self.usb_strip)
        if self.iris_links is not None:
            outer.removeWidget(self.iris_links)
            self.attach(connection, self.iris_links)

        self.base_route = ComboBox()
        self.base_route.setModel(self.launch_links.selector.model())
        self.base_route.setAccessibleName("Base station away antenna route")
        self.base_route.currentIndexChanged.connect(self.launch_links.selector.setCurrentIndex)
        route = row(label("COMMUNICATION ROUTE", "eyebrow"), self.base_route)
        route.addWidget(label("Ethernet / PoE · 4 × LTU-XR · Open Missions to connect", "muted"), 1)
        outer.insertLayout(1, route)

        # Two compact rows leave room for a large state badge on a laptop display.
        metrics = self.metric_strip.layout()
        readings = QWidget()
        grid = QGridLayout(readings)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(5)
        for i in range(metrics.count()):
            grid.addWidget(metrics.takeAt(0).widget(), i // 3, i % 3)
        for i in range(3):
            grid.setColumnStretch(i, 1)
        metrics.addWidget(self.rocket_state_badge)
        metrics.addWidget(readings, 1)

        index = outer.indexOf(self.flight_board)
        outer.removeWidget(self.flight_board)
        self.base_tabs = QTabWidget()
        self.base_tabs.setAccessibleName("Base station workspace")
        self.base_tabs.setDocumentMode(True)
        self.base_tabs.tabBar().setDrawBase(False)
        self.base_tabs.addTab(self.flight_board, "Flight")
        for key, title in (
            ("systems", "Systems"),
            ("mission", "Mission && replay"),
            ("network", "Network"),
            ("simulation", "3D simulation"),
        ):
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(0, 7, 0, 0)
            grid.setSpacing(7)
            self.base_grids[key] = grid
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.base_tabs.addTab(scroll, title)
        outer.insertWidget(index, self.base_tabs, 1)
        self.flight_grid.setContentsMargins(0, 7, 0, 0)

    def place_base_station_cards(self):
        self.companion.hide()
        for args in (
            ("attitude", 0, 0, 2, 1),
            ("altitude", 0, 1),
            ("trajectory", 1, 1),
            ("telemetry", 0, 2),
            ("gps", 1, 2),
        ):
            self.place(self.flight_grid, *args)
        for i, weight in enumerate((29, 38, 33)):
            self.flight_grid.setColumnStretch(i, weight)
        self.flight_grid.setRowStretch(0, 6)
        self.flight_grid.setRowStretch(1, 4)
        sections = {
            "systems": (
                ("commands", 0, 0), ("cells", 1, 0, 2, 1),
                ("power", 0, 1, 2, 1), ("bms", 2, 1),
                ("recovery", 0, 2, 3, 1),
                ("actuators", 3, 0, 1, 3),
                ("gnc_rates", 4, 0), ("gnc_angles", 4, 1, 1, 2),
            ),
            "mission": (("mission", 0, 0, 2, 1), ("sessions", 0, 1), ("diagnostics", 1, 1)),
            "network": (("connection", 0, 0, 1, 2), ("pointing", 1, 0), ("network", 1, 1)),
            "simulation": (("flight3d", 0, 0),),
        }
        for section, cards in sections.items():
            grid = self.base_grids[section]
            for args in cards:
                self.place(grid, *args)
            for column in range(max(item[2] + (item[4] if len(item) > 4 else 1) for item in cards)):
                grid.setColumnStretch(column, 1)
            for r in range(max(item[1] + (item[3] if len(item) > 3 else 1) for item in cards)):
                grid.setRowStretch(r, 1)
        self.base_grids["systems"].setRowMinimumHeight(4, 210)
        self.base_grids["mission"].setRowStretch(1, 3)
        self.base_grids["network"].setRowStretch(0, 0)
        if not self.flight_3d_dialog.isVisible():
            self.flight_3d_dialog.timer.stop()

    def build_flight_cards(self):
        self.flight_3d_dialog = EmbeddedFlightView(self.controller, self)
        scene = self.flight_3d_dialog
        scene.setWindowFlags(Qt.WindowType.Widget)
        scene.setMinimumSize(0, 0)
        scene.view.setMinimumSize(0, 0)
        # Rearrange its controls into two rows without changing the playback engine.
        old = scene.layout()

        def clear(layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().hide()
                if item.layout():
                    clear(item.layout())

        clear(old)
        old.setContentsMargins(0, 0, 0, 0)
        old.setSpacing(3)
        old.addLayout(
            row(
                scene.camera,
                scene.follow,
                scene.projection,
                scene.velocity,
                scene.size,
                button("Fit", scene.view.fit),
            )
        )
        scene.follow.setText("Follow")
        scene.projection.setText("Ground")
        scene.view.setMinimumHeight(130)
        old.addWidget(scene.view, 1)
        old.addLayout(row(scene.play_button, scene.rewind, scene.speed, scene.link, scene.events))
        scene.link.setText("Monitor time")
        old.addWidget(scene.slider)
        old.addWidget(scene.status)
        for w in (scene.view, scene.slider, scene.status):
            w.show()
        scene.title.hide()
        scene.status.setFixedHeight(28)
        layout = self.card("flight3d", "FLIGHT / 3D simulation & events")
        self.attach(layout, scene, 1)
        layout = self.card("trajectory", "GROUND TRACK / reference & actual")
        self.attach(layout, self.trajectory_plot, 1)
        layout.addLayout(row(self.view, button("Import…", self.load_reference)))
        self.attach(layout, self.reference_label)
        self.reference_label.setFixedHeight(26)
        layout = self.card("altitude", "VERTICAL PROFILE / m")
        self.attach(layout, self.altitude_plot, 1)
        layout = self.card("attitude", "ROCKET / orientation & flight status")
        self.attach(layout, self.attitude, 1)
        for key, title, graph in (
            ("gnc_rates", "ANGULAR RATES / °/s", self.rate_plot),
            ("gnc_angles", "INTEGRATED ROTATION / °", self.angle_plot),
        ):
            self.attach(self.card(key, title), graph, 1)
        layout = self.card("actuators", "GNC / canards, tabs & legacy channels")
        self.attach(layout, self.actuators, 1)
        note = label("Four recorded drive values; new actuator feedback unavailable.", "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.actuator_note = note

    def build_pointer_cards(self):
        layout = self.card("antenna", "AWAY POINTER / illustration" if self.launch_station else "ANTENNA / physical assembly")
        layout.addLayout(
            row(
                *(
                    button(name, lambda checked=False, n=name: self.mount_camera(n))
                    for name in ("Perspective", "Front", "Side", "Top")
                )
            )
        )
        self.attach(layout, self.mount, 1)
        self.mount.display_center = (0, 2.25, 0)
        self.mount.display_padding = 20
        self.mount.show_hints = False
        self.mount.setToolTip("Drag to orbit · Scroll to zoom · Double-click to reset")
        if self.launch_station:
            from .launch_link_panel import LaunchLinkPanel

            self.remote_pointer_caption = label("Select an away pointer · pose unavailable", "muted")
            self.remote_pointer_caption.setWordWrap(True)
            layout.addWidget(self.remote_pointer_caption)
            self.launch_links = LaunchLinkPanel(self.controller, self.profile)
            self.attach(self.card("pointing", "COMMUNICATION / away antenna selection"), self.launch_links, 1)
            return
        self.attach(layout, self.pointer_sent)
        layout = self.card("pointing", "POINTING / control & rehearsal")
        if self.profile.layout == "away":
            self.pointer_owner = label("", "section")
            self.request_control = button("Request control back", self.request_pointer_return)
            layout.addLayout(row(self.pointer_owner, self.request_control))
            self.request_control.hide()
        layout.addLayout(row(self.pointer_pose, self.virtual_connect))
        layout.addLayout(
            row(label("Azimuth °"), self.azimuth, label("Elevation °"), self.elevation, self.point_button)
        )
        jogs = [w for w in self.pointer_controls if isinstance(w, QPushButton) and w is not self.point_button]
        layout.addLayout(row(*jogs, self.zero_button))
        layout.addLayout(row(self.track_button, self.hold_button))
        self.attach(layout, self.pointer_status)
        self.attach(layout, self.ground_gps_title)
        self.attach(layout, self.ground_gps)
        layout.addLayout(row(self.freeze_gps, button("Antenna location…", self.edit_pointer_mission)))
        # Preserve visibility switching driven by refresh_virtual_pointer().
        virtual = self.virtual_panel.layout()
        while virtual.count():
            item = virtual.takeAt(0)
            if item.widget():
                item.widget().hide()
        virtual.setContentsMargins(0, 2, 0, 0)
        virtual.setSpacing(3)
        virtual.addLayout(row(self.virtual_follow, self.virtual_reset, self.virtual_speed))
        for w in (self.virtual_slider, self.virtual_clock, self.virtual_pose, self.virtual_location):
            virtual.addWidget(w)
            w.show()
        self.attach(layout, self.virtual_panel)
        layout.addStretch()

    def request_pointer_return(self):
        if self.station_network and self.station_network.away_pointer:
            self.station_network.away_pointer.request_return()
            self.refresh_away_owner()

    def refresh_away_owner(self):
        link = self.station_network.away_pointer if self.station_network else None
        remote = self.controller.pointer_remote
        name = f"GS{self.profile.station[-1]}"
        self.pointer_owner.setText(f"{name} antenna · {'Base' if remote else 'Away'} control")
        self.pointer_owner.setStyleSheet(f"color: {COLORS['gold' if remote else 'accent']};")
        self.request_control.setVisible(remote)
        self.request_control.setEnabled(bool(link and not link.requested))
        self.request_control.setText("Return requested" if link and link.requested else "Request control back")
        if remote:
            self.pointer_pose.setText("BASE TRACKING" if self.controller.tracking else "BASE CONTROL")

    def build_system_cards(self):
        for stream, title in self.controller.video_labels.items():
            v = self.video_widgets[stream]
            layout = self.card(stream, f"{title.upper()} / USB video receiver")
            self.attach(layout, v["image"], 1)
            self.attach(layout, v["status"])
            v["status"].setFixedHeight(18)
            video_row = row(
                v["camera"],
                button("Find", lambda: self.controller.submit("cameras", camera_devices)),
                v["start"],
                v["stop"],
                v["file"],
            )
            video_row.setStretch(0, 1)
            layout.addLayout(video_row)
        if self.profile.station == "base" and self.profile.role == "video":
            from .video_wall import VideoWall

            controls = QWidget()
            local = QVBoxLayout(controls)
            local.setContentsMargins(0, 0, 0, 0)
            v = self.video_widgets.get("digital") or {"status": QLabel("Mission remote video"), "camera": QComboBox(),
                    "start": QPushButton(), "stop": QPushButton(), "file": QPushButton()}
            local.addWidget(v["status"])
            local.addLayout(row(
                v["camera"], button("Find", lambda: self.controller.submit("cameras", camera_devices)),
                v["start"], v["stop"], v["file"],
            ))
            self.video_wall = VideoWall(self.profile, local_controls=controls)
            self.attach(self.card("video_wall", "VIDEO / launch site & away stations"), self.video_wall, 1)
        rp = self.rocket_panel
        for key, title, widget in (
            ("telemetry", "ROCKET / full telemetry", rp.telemetry),
            ("gps", "ROCKET / GPS", rp.gps),
            ("servos", "LEGACY SERVOS", rp.servos),
            ("cells", "BATTERY CELLS / V", rp.cells),
            ("power", "POWER RAILS / requested & measured", rp.power),
            ("bms", "BMS / enabled & triggered protections", rp.protections),
        ):
            self.attach(self.card(key, title), widget, 1)
        layout = self.card("commands", "ROCKET COMMANDS")
        grid = QGridLayout()
        grid.setSpacing(4)
        for i, command in enumerate(
            ("advance_state", "zero_pitchYawRoll", "zero_alt", "zero_velo", "zero_servos", "pd_activate")
        ):
            grid.addWidget(rp.buttons[command], i // 3, i % 3)
        layout.addLayout(grid)
        for title, name in (
            ("Roll °", "set_roll_control_servo_angle"),
        ):
            layout.addLayout(row(label(title), rp.servo_inputs[name], rp.buttons[name]))
        layout.addLayout(row(label("VTX"), *rp.vtx_buttons))
        layout = self.card("recovery", "RECOVERY / continuity, arm & fire")
        self.attach(layout, rp.pyros, 1)
        layout.addLayout(row(rp.buttons["arm_pyros"], rp.buttons["fire_pyros"]))
        emergency = QGridLayout()
        emergency.setSpacing(4)
        for i, command in enumerate(
            ("EMERG_DEPLOY_PISTON", "EMERG_DEPLOY_BP_WELLS", "EMERG_DEPLOY_TD", "EMERG_DEPLOY_ALL")
        ):
            emergency.addWidget(rp.buttons[command], i // 2, i % 2)
        layout.addLayout(emergency)

    def build_operations_cards(self):
        layout = self.card("mission", "MISSION / launch, wind & OpenRocket")
        layout.addLayout(
            row(
                button("Configure…", self.edit_mission),
                button("Open mission…", self.load_mission),
                button("Save mission…", self.save_mission),
            )
        )
        self.attach(layout, self.mission_summary)
        self.mission_summary.setMaximumHeight(32)
        self.attach(layout, self.wind_table, 1)
        layout.addLayout(
            row(
                button("+ Layer", lambda: self.add_wind_row(1000, 0, 0)),
                button("− Layer", self.remove_wind_row),
                button("Apply", lambda: self.guard(self.apply_wind)),
                button("Import", self.import_wind),
                button("Export", self.export_wind),
            )
        )
        self.attach(layout, self.wind_status)
        self.wind_status.setMaximumHeight(28)
        self.weather_time.setToolTip("Weather valid time, UTC ISO 8601")
        self.weather_msl.setToolTip("Launch elevation above mean sea level, metres")
        layout.addLayout(
            row(
                label("UTC"),
                self.weather_time,
                label("MSL m"),
                self.weather_msl,
                button("Weather", self.fetch_weather),
            )
        )
        layout.addLayout(
            row(self.model_path, button("Model…", self.choose_model), button("Motors…", self.choose_motors))
        )
        self.attach(layout, self.motor_status)
        self.motor_status.setMaximumHeight(18)
        layout.addLayout(
            row(
                button("Run simulation", lambda: self.guard(self.start_simulation), True),
                button(
                    "Cancel",
                    lambda: self.controller.simulation.cancel() if self.controller.simulation else None,
                ),
            )
        )
        self.attach(layout, self.sim_status)
        self.sim_status.setMaximumHeight(32)
        layout = self.card("sessions", "FLIGHT FILE / recording & replay")
        layout.addLayout(
            row(
                button("Open flight…", self.open_flight),
                button("Save flight…", self.save_flight),
                button("Session…", self.open_session),
                button("CSV import", self.import_legacy_csv),
                button("CSV export", self.export_session),
            )
        )
        self.attach(layout, self.flight_file_status)
        self.flight_file_status.setMaximumHeight(27)
        self.attach(layout, self.session_status)
        self.session_status.setMaximumHeight(27)
        self.session_replay_layout = layout
        self.replay_controls = QWidget()
        playback = QVBoxLayout(self.replay_controls)
        playback.setContentsMargins(0, 0, 0, 0)
        playback.setSpacing(4)
        self.attach(playback, self.replay_slider)
        playback.addLayout(
            row(self.play, self.step_button, self.speed, self.replay_clock, self.align_time_button)
        )
        layout.addWidget(self.replay_controls)
        self.align_time_button.setText("Set t = 0")
        self.play.setText("Play / pause")
        layout = self.card("diagnostics", "DIAGNOSTICS / alerts, decoded sample & events")
        layout.addLayout(row(self.alert_status, button("Acknowledge", self.controller.acknowledge_alerts)))
        self.attach(layout, self.link_stats)
        panes = QHBoxLayout()
        for w in (self.details, self.log_view, self.timeline):
            w.setMinimumSize(0, 0)
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            panes.addWidget(w, 1)
            w.show()
        layout.addLayout(panes, 1)
        from .station_panel import StationNetworkPanel

        self.network_panel = StationNetworkPanel(self.controller)
        if self.launch_station:
            self.network_panel.topology.setText(
                f"{self.profile.station_label}: Ethernet / PoE to four LTU-XR links.\n"
                "Use Missions for live station connections. This panel displays one peer's snapshots."
            )
            self.network_panel.topology.setToolTip("The existing manual status link does not enable uplink, remote pointer control or video relay.")
        if self.profile_locked:
            self.network_panel.station_name.setText(
                f"{self.profile.station_label} · {self.profile.role.title()}"
            )
        network_title = "APRS / manual status link" if self.controller.vehicle == "iris" else "Manual status link"
        self.attach(self.card("network", network_title), self.network_panel, 1)

    def place(self, grid, key, r, c, rs=1, cs=1):
        widget = self.cards[key]
        grid.addWidget(widget, r, c, rs, cs)
        widget.show()

    def set_station_mode(self, value, persist=True):
        if not self.workspace_ready:
            return
        if value not in ("base", "away", "video", "launch_v2"):
            raise ValueError("Station mode must be base, launch_v2, away or video")
        if self.profile_locked and value != self.profile.layout:
            return
        if value == "launch_v2" and self.base_tabs is None:
            raise ValueError("Choose Base station · Launch v2 at startup to configure its launch hardware")
        self.station_mode = value
        video = value == "video"
        self.setMinimumSize(*(1000, 600) if video else (1280, 800))
        self.workspace_title.setText("BASE STATION" if self.main_base or value == "launch_v2" else "VIDEO / v0a" if video else "ROCKET / v0a")
        for widget in (self.mission_label, self.poll_button, self.health, self.metric_strip, self.banner):
            widget.setVisible(not video)
        # Playback controls have one owner and retain their signals and state.
        (self.video_replay_layout if video else self.session_replay_layout).addWidget(self.replay_controls)
        self.replay_controls.show()
        self.align_time_button.setVisible(not video)
        self.mount.zoom = 1.4 if value == "base" else 1.0
        for grid in (self.flight_grid, self.systems_grid, *self.base_grids.values()):
            while grid.count():
                item = grid.takeAt(0)
                if item.widget():
                    item.widget().hide()
            for i in range(16):
                grid.setRowStretch(i, 0)
                grid.setColumnStretch(i, 0)
        for panel in self.cards.values():
            panel.hide()
        if value == "base" and self.main_base:
            self.place_main_base_cards()
        elif value == "base":
            for args in (
                ("flight3d", 0, 0, 2, 2),
                ("trajectory", 2, 0, 1, 1),
                ("altitude", 2, 1, 1, 1),
                ("antenna", 0, 2, 1, 1),
                ("pointing", 1, 2, 2, 1),
                ("attitude", 0, 3, 2, 2),
                ("gnc_rates", 2, 3, 1, 1),
                ("gnc_angles", 2, 4, 1, 1),
                ("actuators", 3, 0, 1, 5),
            ):
                self.place(self.flight_grid, *args)
            for i, weight in enumerate((32, 24, 24, 20)):
                self.flight_grid.setRowStretch(i, weight)
            for i, weight in enumerate((20, 20, 30, 15, 15)):
                self.flight_grid.setColumnStretch(i, weight)
            # Four columns keep every former tab and nested tab in view.
            for args in (
                ("telemetry", 0, 0, 2, 1),
                ("gps", 0, 1, 2, 1),
                ("servos", 2, 0, 1, 1),
                ("cells", 2, 1, 1, 1),
                ("diagnostics", 3, 0, 1, 2),
                ("commands", 0, 2, 1, 1),
                ("power", 1, 2, 1, 1),
                ("bms", 2, 2, 1, 1),
                ("recovery", 3, 2, 1, 1),
                ("mission", 0, 3, 2, 1),
                ("sessions", 2, 3, 1, 1),
                ("network", 3, 3, 1, 1),
            ):
                self.place(self.systems_grid, *args)
            for i, weight in enumerate((23, 31, 15, 31)):
                self.systems_grid.setRowStretch(i, weight)
            for i, weight in enumerate((22, 22, 25, 31)):
                self.systems_grid.setColumnStretch(i, weight)
            if self.isVisible():
                self.companion.show()
        elif value == "launch_v2":
            self.place_base_station_cards()
        elif value == "away":
            self.companion.hide()
            for args in (
                ("antenna", 0, 0, 2, 1),
                ("pointing", 2, 0, 2, 1),
                ("attitude", 0, 1, 2, 1),
                ("altitude", 2, 1, 2, 1),
                ("telemetry", 0, 2, 2, 1),
                ("gps", 2, 2, 2, 1),
            ):
                self.place(self.flight_grid, *args)
            for i in range(4):
                self.flight_grid.setRowStretch(i, 1)
            for i, weight in enumerate((42, 30, 28)):
                self.flight_grid.setColumnStretch(i, weight)
        else:
            self.companion.hide()
            if self.video_wall is not None:
                self.place(self.flight_grid, "video_wall", 0, 0)
                self.flight_grid.setColumnStretch(0, 1)
            else:
                for column, stream in enumerate(self.controller.video_streams):
                    self.place(self.flight_grid, stream, 0, column)
                    self.flight_grid.setColumnStretch(column, 1)
            self.flight_grid.setRowStretch(0, 1)
        title_profile = self.profile if self.profile_locked else profile_for_layout(value, self.profile)
        self.setWindowTitle(title_profile.window_title)
        self.companion.setWindowTitle(f"{title_profile.window_title} · Systems")
        self.station_selector.blockSignals(True)
        self.station_selector.setCurrentIndex(self.station_selector.findData(value))
        self.station_selector.blockSignals(False)
        if persist:
            try:
                self.station_path.parent.mkdir(parents=True, exist_ok=True)
                self.station_path.write_text(json.dumps({"station": value}, indent=2) + "\n")
            except OSError as exc:
                self.statusBar().showMessage(f"Workspace preference not saved: {exc}", 8000)
        self.last_ui = self.last_table = 0
        self.refresh()
        QTimer.singleShot(0, self.rescale_videos)

    def open_flight_3d(self):
        if not self.workspace_ready or self.main_base:
            return
        if self.profile_locked and self.profile.role == "video":
            return
        if self.profile_locked and self.profile.layout == "away":
            if self.away_flight_dialog is None:
                self.away_flight_dialog = Flight3DDialog(self.controller, self)
            self.away_flight_dialog.show()
            self.away_flight_dialog.raise_()
            self.away_flight_dialog.activateWindow()
            return
        if self.station_mode == "launch_v2":
            self.base_tabs.setCurrentIndex(4)
        elif self.station_mode != "base":
            self.set_station_mode("base")
        self.flight_3d_dialog.load_reference()
        self.flight_3d_dialog.tick()
        self.activateWindow()
        self.cards["flight3d"].setFocus()

    def video_inputs_available(self):
        # Station USB video receivers work independently of the telemetry board.
        return self.controller.mode != "REPLAY"

    def start_camera(self, stream="digital"):
        # The video computer has USB receivers, but no telemetry PCB (board diagram).
        if self.controller.mode == "REPLAY":
            raise ValueError("Close replay before selecting a USB receiver")
        source = self.video_widgets[stream]["camera"].currentData()
        if source is None or source == "":
            raise ValueError("Find and select a USB camera first")
        self.controller.start_video("camera", source, stream=stream)
        self.update_camera_choices()

    def connect_role(self, role):
        if role not in self.controller.serial_labels or (self.profile_locked and self.profile.role == "video"):
            return
        super().connect_role(role)

    def toggle_connection(self, role):
        if role not in self.controller.serial_labels or (self.profile_locked and self.profile.role == "video"):
            return
        super().toggle_connection(role)

    def video_file(self, stream="digital"):
        if self.controller.mode == "REPLAY":
            return
        path, _ = QFileDialog.getOpenFileName(
            self, f"{stream.title()} video source", "", "Video (*.mp4 *.mkv *.mov *.avi *.ts);;All files (*)"
        )
        if path:
            self.controller.start_video("file", path, stream=stream)

    def refresh_actuators(self):
        if not self.workspace_ready:
            return super().refresh_actuators()
        if self.station_mode == "video":
            return
        if self.canard_panel is not None:
            self.canard_panel.refresh()
            return
        c = self.controller
        channels = {f"Canard {i + 1}": {} for i in range(c.mission.canard_count)}
        channels.update({f"Tab {i + 1}": {} for i in range(4)})
        if c.display_latest:
            channels.update(c.display_latest.actuators)
        self.actuators.setColumnCount(len(channels))
        self.actuators.setRowCount(4)
        self.actuators.setHorizontalHeaderLabels(list(channels))
        self.actuators.setVerticalHeaderLabels(["Requested °", "Measured °", "Drive µs", "Status"])
        self.actuators.verticalHeader().show()
        for column, values in enumerate(channels.values()):
            items = [
                f"{values[k]:.2f}" if finite(values.get(k)) else "—" for k in ("demand", "measured", "drive")
            ]
            items.append("Drive only" if "drive" in values else "Unavailable")
            for r, value in enumerate(items):
                set_cell(self.actuators, r, column, value)

    def arrange_displays(self):
        screens = QApplication.screens()
        primary = self.screen() or screens[0]
        second = next((s for s in screens if s is not primary), primary)
        windows = (
            ((self, primary), (self.companion, second))
            if self.station_mode == "base" and not self.main_base else ((self, primary),)
        )
        for window, screen in windows:
            rect = screen.availableGeometry()
            window.setGeometry(rect.adjusted(4, 4, -4, -4))
            window.show()
        if second is primary and self.station_mode == "base" and not self.main_base:
            self.companion.move(primary.availableGeometry().topLeft() + QPoint(28, 28))
            self.statusBar().showMessage(
                "One display detected. Connect a second display, then choose Arrange displays.", 12000
            )

    def screens_changed(self, *_):
        if self.workspace_ready and self.auto_place:
            QTimer.singleShot(100, self.arrange_displays)

    def showEvent(self, event):
        super().showEvent(event)
        if self.workspace_ready:
            if self.station_mode == "base" and not self.main_base:
                self.companion.show()
            if self.auto_place:
                QTimer.singleShot(0, self.arrange_displays)

    def rescale_videos(self):
        for stream, pixmap in self.last_pixmaps.items():
            view = self.video_widgets[stream]["image"]
            if pixmap and view.isVisible():
                view.setPixmap(
                    pixmap.scaled(
                        view.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

    def show_frame(self, stream, data):
        # Keep receiving and retaining frames when another workspace is visible;
        # avoid scaling hidden video surfaces or restarting a camera on return.
        image = QImage(data, WIDTH, HEIGHT, WIDTH * 3, QImage.Format.Format_RGB888).copy()
        pixmap = self.last_pixmaps[stream] = QPixmap.fromImage(image)
        if stream == "digital":
            self.last_pixmap = pixmap
            if self.video_wall is not None:
                self.update_local_video_context()
                self.video_wall.set_local_frame(pixmap)
        view = self.video_widgets[stream]["image"]
        if view.isVisible():
            view.setPixmap(
                pixmap.scaled(
                    view.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def reset_video_frame(self, stream):
        super().reset_video_frame(stream)
        if stream == "digital" and self.video_wall is not None:
            self.video_wall.reset_local_frame("Local digital camera not started")

    def update_local_video_context(self):
        if self.video_wall is None:
            return
        c = self.controller
        if "digital" not in c.video_streams:
            return
        state = c.video_streams["digital"]
        worker = state.worker
        error = state.error or (worker.error if worker else "")
        if c.mode == "REPLAY":
            label = "Replay · paused" if state.replay_paused or not c.replay_playing else "Replay · playing"
            self.video_wall.set_local_source(f"Replay · unavailable: {error}" if error else label)
        elif error:
            self.video_wall.set_local_source(f"Local video · unavailable: {error}")
        elif not state.config:
            self.video_wall.set_local_source("Local video · stopped")
        elif state.config[0] == "file":
            self.video_wall.set_local_source("Local video file")
        elif state.config[0] == "camera":
            active = bool(worker and not worker.stopped.is_set() and worker.thread.is_alive())
            live = bool(active and worker.last_frame)
            label = "Local USB camera" if live else (
                "Local USB camera · awaiting frames" if active else "Local USB camera · starting"
            )
            if worker and not active:
                label = "Local USB camera · stopped"
            self.video_wall.set_local_source(label, live=live)
        else:
            self.video_wall.set_local_source("Local video source")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.workspace_ready and self.station_mode == "video":
            QTimer.singleShot(0, self.rescale_videos)

    def refresh_plots(self, force=False):
        if self.workspace_ready and self.station_mode == "video":
            return
        super().refresh_plots(force=force)

    def refresh(self):
        previous = self.last_ui
        super().refresh()
        if not self.workspace_ready or self.last_ui == previous:
            return
        c = self.controller
        video = self.station_mode == "video"
        units = DisplayUnits(c.settings.display_units)
        for key, title in (("altitude", "VERTICAL PROFILE / " + units.unit("distance")),
                           ("gnc_rates", "ANGULAR RATES / " + units.unit("rate"))):
            if key in self.cards:
                self.cards[key].layout().itemAt(0).widget().setText(title)
        from .balius_states import balius_state_name

        self.rocket_state_badge.update_state(
            c.display_latest, mode=c.mode, fresh=c.display_fresh,
            state_name=balius_state_name(c.display_latest) if self.main_base and c.vehicle == "balius" else None,
        )
        if self.main_base:
            self.record_button.hide()
            self.mode.hide()
            self.mission_label.hide()
            self.configure_main_base_actions()
            self.canard_panel.refresh()
            if self.station_network is None:
                self.away_connections.refresh()
        self.update_local_video_context()
        if self.profile_locked and self.profile.role == "video":
            for key, action in self.legacy_actions.items():
                if key != "log":
                    action.setEnabled(False)
        self.usb_strip.setVisible(not video)
        if self.launch_uplink is not None:
            self.launch_uplink.refresh()
        self.video_replay_bar.setVisible(video and c.mode == "REPLAY")
        if video:
            self.record_button.setText("Stop recording" if c.recorder else "Start recording")
            self.video_replay_status.setText(
                f"Recorded session · {Path(c.reader.path).name}" if c.reader
                else "Open a recorded flight or session to play its video."
            )
            self.video_notice.setText(
                (c.recorder.error or "Recording video to the current session.") if c.recorder else ""
            )
        self.video_notice.setVisible(video and c.recorder is not None)
        status = "   /   ".join(
            self.connection_tiles[k].text().replace("● ", "") for k in ("ground", "rocket", "pointer")
        )
        self.health.setText("USB TELEMETRY · RADIO LINK · ANTENNA   /   " + status)
        if self.launch_station:
            self.launch_links.refresh()
            selected = c.selected_away_station
            if self.base_route is not None:
                previous = self.base_route.blockSignals(True)
                self.base_route.setCurrentIndex(max(0, self.base_route.findData(selected)))
                self.base_route.blockSignals(previous)
            if self.main_base:
                self.pointer_preview.refresh()
            else:
                self.remote_pointer_caption.setText(
                    f"Away station {selected[-1]} · illustration only · remote pose unavailable"
                    if selected else "Select an away pointer · pose unavailable"
                )
                self.mount.setVisible(selected is not None)
            local_status = " / ".join(self.connection_tiles[k].text().replace("● ", "") for k in ("ground", "rocket"))
            network = self.station_network.summary() if self.station_network else "Network off"
            self.health.setText("LOCAL TELEMETRY · " + local_status + "   /   " + network)
            if self.main_base:
                self.health.setText("UPLINK UNKNOWN" + (" · IRIS TARGET UNKNOWN" if self.iris_links is not None else ""))
                self.health.setToolTip(local_status + " · " + network)
            if self.station_mode == "launch_v2" and self.iris_links is not None:
                self.health.setText(self.health.text() + "   /   IRIS BOARD TARGET · UNKNOWN")
            if c.mode == "LIVE":
                self.banner.setText(self.banner.text() + " · UPLINK SWITCH PROTOCOL PENDING")
        if self.profile.layout == "away":
            self.refresh_away_owner()
        self.secondary_health.setText(c.mode + " · " + self.connection_tiles["rocket"].text())
        self.secondary_banner.setText(self.banner.text())
        self.network_panel.refresh()
        if self.iris_links is not None:
            self.iris_links.refresh()
        if c.mode != "REPLAY" and any(s.worker and s.worker.last_frame for s in c.video_streams.values()):
            self.record_button.setEnabled(True)
            self.legacy_actions["log"].setEnabled(True)
        if video:
            return
        for table in (
            self.actuators,
            self.rocket_panel.telemetry,
            self.rocket_panel.gps,
            self.rocket_panel.servos,
            self.rocket_panel.cells,
            self.rocket_panel.power,
            self.rocket_panel.protections,
            self.rocket_panel.pyros,
            self.wind_table,
        ):
            for index in range(table.rowCount()):
                table.setRowHeight(index, 19)
        for table, names in (
            (
                self.rocket_panel.telemetry,
                (
                    "State",
                    "RSSI (dBm)",
                    "RX RSSI (dBm)",
                    "Baro altitude (m)",
                    "Max baro altitude (m)",
                    "Roll gyro total (°)",
                    "Integrated velocity (m/s)",
                    "Legacy tilt proxy (°)",
                    "Temperature (°C)",
                    "Last reception (ms)",
                    "Packet number",
                ),
            ),
            (
                self.rocket_panel.gps,
                (
                    "GPS fix",
                    "Latitude",
                    "Longitude",
                    "Altitude (m)",
                    "Max altitude (m)",
                    "Horizontal precision (m)",
                    "Vertical precision (m)",
                    "Satellites",
                ),
            ),
        ):
            table.setRowCount(len(names))
            for r, name in enumerate(names):
                set_cell(table, r, 0, DisplayUnits(c.settings.display_units).label(name))
                if not c.display_latest:
                    set_cell(table, r, 1, "—")
                table.setRowHeight(r, 19)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            table.setColumnWidth(0, round(table.viewport().width() * 0.58))
        set_cell(self.rocket_panel.power, 7, 0, "Temp " + DisplayUnits(c.settings.display_units).unit("temperature"))
        for col in (0, 1):
            self.rocket_panel.pyros.horizontalHeader().setSectionResizeMode(
                col, QHeaderView.ResizeMode.ResizeToContents
            )
        # Fixed-size instrument readouts must not hide their final channel/field.
        # Logs, imported wind layers and raw JSON remain bounded scrolling panes.
        for table in (
            self.actuators,
            self.rocket_panel.telemetry,
            self.rocket_panel.gps,
            self.rocket_panel.servos,
            self.rocket_panel.cells,
            self.rocket_panel.power,
            self.rocket_panel.protections,
            self.rocket_panel.pyros,
        ):
            table.setMinimumHeight(
                sum(table.rowHeight(r) for r in range(table.rowCount()))
                + table.horizontalHeader().height()
                + 4
            )
        self.cards["actuators"].setMinimumHeight(
            self.actuators.minimumHeight() + self.actuator_note.sizeHint().height() + 46
        )

    def set_daylight(self, enabled, *, persist=True):
        super().set_daylight(enabled, persist=persist)
        if self.workspace_ready:
            style = self.styleSheet() + COMPACT_STYLE
            self.setStyleSheet(style)
            self.companion.setStyleSheet(style)
            if self.base_tabs is not None:
                self.base_tabs.tabBar().setStyleSheet(
                    f"QTabBar {{ background: {COLORS['bg']}; }}"
                    f"QTabBar::tab {{ background: {COLORS['panel']}; color: {COLORS['muted']};"
                    " padding: 7px 15px; margin-right: 4px; border-top-left-radius: 5px; border-top-right-radius: 5px; }"
                    f"QTabBar::tab:selected {{ color: {COLORS['accent']}; background: {COLORS['raised']};"
                    f" border-bottom: 2px solid {COLORS['accent']}; }}"
                    f"QTabBar::tab:hover {{ color: {COLORS['text']}; }}"
                )

    def closeEvent(self, event):
        if self.closing:
            event.accept()
            return
        self.closing = True
        if self.broadcast is not None:
            self.broadcast.close()
        if self.station_network is not None:
            self.station_network.close()
        if hasattr(self, "away_connections"):
            self.away_connections.shutdown()
        if self.wifi_panel is not None:
            self.wifi_panel.cleanup()
        if self.away_flight_dialog is not None:
            self.away_flight_dialog.close()
        if self.workspace_ready:
            self.network_panel.shutdown()
            if self.video_wall is not None:
                self.video_wall.close()
            self.companion.close()
        super().closeEvent(event)
