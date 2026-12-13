"""Main Base preview and station-specific manual controls."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFrame, QGridLayout,
                               QHBoxLayout, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from .controller import PLAYBACK_RATES, POINTER_JOGS
from .ui import button, label
from .widgets import COLORS, RED_ACTION_STYLE


def direction_pad(jogs, zero, actions):
    pad = QGridLayout()
    pad.setSpacing(2)
    for key, row, col in (("up", 0, 1), ("left", 1, 0), ("zero", 1, 1),
                          ("right", 1, 2), ("down", 2, 1)):
        control = zero if key == "zero" else jogs[key]
        title = "Zero antenna" if key == "zero" else f"Move {key} 5°"
        control.setAccessibleName(title)
        shortcut = actions[key].shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        control.setToolTip(f"{title} ({shortcut})")
        if key != "zero":
            control.setStyleSheet("QPushButton { font-size: 15px; padding: 0px; }")
        pad.addWidget(control, row, col)
    return pad


def angle_field(title, low, high):
    field = QDoubleSpinBox()
    field.setRange(low, high)
    field.setDecimals(1)
    field.setPrefix(title[:2].upper() + " ")
    field.setSuffix("°")
    field.setSingleStep(5)
    field.setAccessibleName(title)
    field.setToolTip(title + " in degrees")
    # The macOS style can collapse the editor to one pixel with NoButtons.
    field.setStyleSheet("QDoubleSpinBox { padding: 0px 1px; }"
                        "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 0px; height: 0px; border: none; }")
    field.setMinimumWidth(61)
    field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return field


class PointerControls(QWidget):
    """All input, including shortcuts, goes through the displayed station's lease."""

    def __init__(self, preview):
        super().__init__(preview)
        self.preview = preview
        self.target = None
        self.setObjectName("transparent")
        self.setStyleSheet("QDoubleSpinBox, QPushButton { padding: 0px 2px; }")
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.azimuth = angle_field("Azimuth", 0, 360)
        self.elevation = angle_field("Elevation", -90, 90)
        self.send = button("Send", self.point, True)
        self.zero = button("Zero", lambda: self.command("zero"))
        self.track = button("Track", self.start_tracking)
        self.hold = button("Hold", lambda: self.command("hold"))
        self.hold.setToolTip("Stop tracking or pause playback. A move in progress may continue.")
        self.jogs = {key: button(symbol, lambda checked=False, k=key: self.command(k))
                     for key, (symbol, _, _) in POINTER_JOGS.items()}
        for control in (*self.jogs.values(), self.zero, self.track, self.hold, self.send,
                        self.azimuth, self.elevation):
            control.setMinimumHeight(19)
            control.setMaximumHeight(34)
            if control not in (self.azimuth, self.elevation):
                control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        for row, field in enumerate((self.azimuth, self.elevation, self.send, self.track)):
            layout.addWidget(field, row, 0)
        window = preview.station_window
        layout.addLayout(direction_pad(self.jogs, self.zero, window.legacy_actions), 0, 1, 3, 1)
        layout.addWidget(self.hold, 3, 1)
        layout.setColumnStretch(0, 5)
        layout.setColumnStretch(1, 6)
        # The launch profile's local serial actions stay hidden and disabled.
        menu = window.menuBar().addMenu("Antenna")
        self.shortcuts = {}
        for key, control in {**self.jogs, "zero": self.zero}.items():
            action = menu.addAction(control.accessibleName(), control.click)
            action.setAutoRepeat(False)
            action.setShortcut(window.legacy_actions[key].shortcut())
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            window.addAction(action)
            self.shortcuts[key] = action
        menu.addSeparator()
        self.site = menu.addAction("Antenna location…", self.edit_location)
        self.gps = menu.addAction("Freeze Away GPS", self.freeze_gps)
        self.playback = QWidget()
        self.playback.setObjectName("transparent")
        timing = QHBoxLayout(self.playback)
        timing.setContentsMargins(0, 0, 0, 0)
        timing.setSpacing(4)
        self.rewind = button("Rewind", lambda: self.command("rewind"))
        self.time = QSlider(Qt.Orientation.Horizontal)
        self.time.setAccessibleName("Away trajectory time")
        self.time.setRange(0, 10000)
        self.time.setTracking(False)
        self.time.valueChanged.connect(self.seek)
        self.clock = label("", "muted")
        self.speed = QComboBox()
        self.speed.setAccessibleName("Away playback rate")
        for rate in PLAYBACK_RATES:
            self.speed.addItem(f"{rate:g}×", rate)
        self.speed.activated.connect(lambda i: self.command("speed", value=self.speed.itemData(i)))
        for widget in (self.rewind, self.time, self.clock, self.speed):
            timing.addWidget(widget, int(widget == self.time))

    def edit_location(self):
        from .network_configuration_ui import StationAssignmentsDialog
        if not self.target:
            return
        station, node, boot, _ = self.target
        window = self.preview.station_window
        dialog = StationAssignmentsDialog(window.station_network, window)
        try:
            for row, peer in enumerate(dialog._rows):
                info = peer["info"]
                if (info["station"], info["node_id"], info["boot_id"]) == (station, node, boot):
                    dialog.table.selectRow(row)
                    dialog.station.setCurrentIndex(dialog.station.findData(station))
                    dialog.update_location.setChecked(True)
                    dialog.exec()
                    break
        finally:
            dialog.deleteLater()

    def point(self):
        self.command("point", [self.azimuth.value(), self.elevation.value()])

    def command(self, action, angles=None, *, value=None):
        if self.target is not None and self.isEnabled():
            self.preview.command(action, angles, self.target, value=value)

    def start_tracking(self):
        self.command("follow" if self.virtual else "track")

    def freeze_gps(self):
        self.command("unfreeze" if self.frozen else "freeze")

    def seek(self, position):
        if self.timing:
            start, end = self.timing["start"], self.timing["end"]
            self.command("seek", value=min(end, start + (end - start) * position / self.time.maximum()))

    def refresh(self, link):
        target = link.target if link else None
        if self.target != target:
            self.target = target
            azimuth, elevation = link.pose if link and link.pose else (0, 0)
            self.azimuth.setValue(azimuth)
            self.elevation.setValue(elevation)
        self.setEnabled(bool(link))
        status = link.status if link else {}
        options = status.get("controls", {})
        ready = bool(link and not link.pending and not options.get("busy"))
        self.virtual = status.get("virtual", False)
        self.frozen = options.get("gps_frozen", False)
        self.timing = options.get("playback")
        self.gps.setVisible(not self.virtual)
        self.gps.setText("Unfreeze Away GPS" if self.frozen else "Freeze Away GPS")
        self.gps.setEnabled(ready and (self.frozen or options.get("gps_ready", False)))
        self.site.setEnabled(ready)
        self.send.setEnabled(ready)
        self.zero.setEnabled(ready)
        for key, control in self.jogs.items():
            control.setEnabled(ready and bool(options))
            self.shortcuts[key].setEnabled(control.isEnabled())
        self.shortcuts["zero"].setEnabled(ready)
        playing = bool(self.timing and self.timing["playing"])
        reason = options.get("track_reason")
        self.track.setText("Tracking" if playing or status.get("tracking") else "Track")
        self.track.setToolTip(reason or ("Follow the Away reference trajectory" if self.virtual
                                         else "Start tracking with Away telemetry"))
        self.track.setEnabled(ready and not reason and not playing and not status.get("tracking")
                              and (not self.virtual or bool(self.timing)))
        self.playback.setVisible(bool(self.timing))
        self.playback.setEnabled(ready)
        if self.timing:
            start, end, now = (self.timing[k] for k in ("start", "end", "time"))
            self.clock.setText(f"{now:.1f} / {end:.1f} s")
            if not self.time.isSliderDown():
                with QSignalBlocker(self.time):
                    self.time.setValue(round((now - start) / (end - start) * self.time.maximum()) if end > start else 0)
            self.speed.setCurrentIndex(self.speed.findData(self.timing["speed"]))


class PointerPreview(QFrame):
    def __init__(self, window):
        super().__init__()
        self.station_window = window
        self.setObjectName("card")
        self.selector = window.launch_links.selector
        self.selector.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.selector.setItemText(0, "Select pointer…")
        for i in range(1, self.selector.count()):
            self.selector.setItemText(i, f"GS{i} · Away {i}")
        self.selector.currentIndexChanged.connect(self.refresh)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 4, 9, 4)
        layout.setSpacing(3)
        header = QHBoxLayout()
        header.addWidget(label("ANTENNA", "section"))
        header.addWidget(self.selector, 1)
        self.take = button("Take control", lambda: self.command("take"))
        self.release = button("Return", lambda: self.command("release"))
        for control in (self.take, self.release):
            control.setObjectName("danger")
            control.setStyleSheet(RED_ACTION_STYLE)
            control.setMinimumWidth(90)
            header.addWidget(control)
        layout.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(7)
        view = QVBoxLayout()
        view.setSpacing(2)
        self.owner = label("", "section")
        self.owner.setWordWrap(True)
        self.owner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.owner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        view.addWidget(self.owner)
        self.mount = window.mount
        self.mount.display_padding = 4
        self.mount.setMinimumSize(0, 0)
        view.addWidget(self.mount, 1)
        self.caption = window.remote_pointer_caption
        self.caption.setMinimumWidth(0)
        self.caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        view.addWidget(self.caption)
        body.addLayout(view, 1)
        self.controls = PointerControls(self)
        self.controls.setMinimumHeight(self.controls.minimumSizeHint().height())
        self.controls.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        body.addWidget(self.controls, 1)
        layout.addLayout(body, 1)
        layout.addWidget(self.controls.playback)
        self.refresh()

    def link(self):
        bridge = self.station_window.station_network
        return bridge.base_pointer if bridge else None

    def command(self, action, angles=None, target=None, *, value=None):
        link = self.link()
        if not link:
            return
        self.station_window.guard(lambda: link.command(action, angles, target=target or self.displayed_target, value=value))
        self.refresh()

    def refresh(self):
        link = self.link()
        station = self.station_window.controller.selected_away_station
        name = f"GS{station[-1]}" if station else ""
        target = link.target if link and link.target and link.target[0].upper() == name else None
        self.displayed_target = target
        controlled = bool(target and link.controlled)
        requested = controlled and link.status.get("requested")
        pose = link.pose if target else None
        self.selector.setEnabled(not controlled and not (link and link.pending))
        self.mount.setVisible(bool(pose))
        if pose:
            self.mount.set_pose(*pose)
        if not target:
            owner = f"{name} · No live pointer" if name else "Choose an Away station"
            caption = "Orientation unavailable"
        else:
            owner = (f"{name} requests control" if requested else
                     f"{name} · Base control" if controlled else f"{name} · Away control")
            source = "Virtual" if link.status.get("virtual") else "Target"
            caption = (f"{source} · AZ {round(pose[0], 1):g}°  EL {round(pose[1], 1):g}°" if pose
                       else "Target unavailable")
            if not link.available:
                caption += " · Connect Away to Base"
            elif link.error:
                caption = link.error
            elif controlled and link.pending:
                caption += " · Waiting for Away…"
            elif controlled and link.status.get("tracking"):
                caption += " · Tracking"
        self.owner.setText(owner)
        color = COLORS["gold" if requested else "accent" if controlled else "text"]
        self.owner.setStyleSheet(f"color: {color};")
        self.caption.setText(caption)
        self.take.setVisible(not controlled)
        self.take.setEnabled(bool(target and link.available and not link.pending))
        self.take.setText("Waiting…" if target and link.pending else "Take control")
        self.controls.refresh(link if controlled else None)
        self.setMinimumHeight(self.minimumSizeHint().height() if self.controls.timing else 0)
        self.release.setVisible(controlled)
        self.release.setToolTip(f"Return control to {name}")
