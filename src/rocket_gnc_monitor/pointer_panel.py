"""Main Base preview and station-specific manual controls."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDoubleSpinBox, QFrame, QHBoxLayout,
                               QSizePolicy, QVBoxLayout)

from .ui import button, label
from .widgets import COLORS, MountView


def angle_field(low, high):
    field = QDoubleSpinBox()
    field.setRange(low, high)
    field.setDecimals(1)
    field.setSuffix("°")
    field.setSingleStep(5)
    return field


class PointerControls(QDialog):
    def __init__(self, preview, link):
        super().__init__(preview)
        self.preview = preview
        self.target = link.target
        self.setWindowTitle(f"{self.target[0].upper()} antenna · Base control")
        self.resize(440, 480)
        layout = QVBoxLayout(self)
        self.owner = label("", "section")
        layout.addWidget(self.owner)
        self.mount = MountView()
        self.mount.display_center = (0, 2.25, 0)
        self.mount.setMinimumSize(300, 230)
        layout.addWidget(self.mount, 1)
        self.readout = label("")
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.readout)
        fields = QHBoxLayout()
        self.azimuth = angle_field(0, 360)
        self.elevation = angle_field(-90, 90)
        for title, field in (("Azimuth", self.azimuth), ("Elevation", self.elevation)):
            field.setAccessibleName(title)
            fields.addWidget(label(title))
            fields.addWidget(field, 1)
        if link.pose:
            self.azimuth.setValue(link.pose[0])
            self.elevation.setValue(link.pose[1])
        self.send = button("Send", self.point, True)
        fields.addWidget(self.send)
        layout.addLayout(fields)
        commands = QHBoxLayout()
        self.zero = button("Zero", lambda: self.command("zero"))
        self.track = button("Start tracking", lambda: self.command("track"))
        self.hold = button("Hold", lambda: self.command("hold"))
        self.hold.setToolTip("Stop sending tracking targets. A move in progress may continue.")
        self.give_back = button("Return control", lambda: self.command("release"))
        for control in (self.zero, self.track, self.hold, self.give_back):
            control.setAutoDefault(False)
            commands.addWidget(control)
        layout.addLayout(commands)
        self.result = label("", "muted")
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        self.refresh(link)

    def point(self):
        self.command("point", [self.azimuth.value(), self.elevation.value()])

    def command(self, action, angles=None):
        self.preview.command(action, angles, self.target)

    def refresh(self, link):
        if not link or self.target != link.target or not link.controlled:
            self.close()
            return
        name = self.target[0].upper()
        requested = link.status.get("requested")
        self.owner.setText(f"Base controls {name} antenna" + (" · Return requested" if requested else ""))
        self.mount.setVisible(bool(link.pose))
        if link.pose:
            self.mount.set_pose(*link.pose)
        self.readout.setText(self.preview.caption.text())
        self.result.setText(link.error or ("Waiting for Away…" if link.pending else
                            "Tracking" if link.status.get("tracking") else "Manual control"))
        self.track.setVisible(not link.status.get("virtual"))
        self.track.setEnabled(not link.pending and not link.status.get("tracking"))
        self.send.setEnabled(not link.pending)
        self.zero.setEnabled(not link.pending)
        self.give_back.setText(f"Return to {name}")


class PointerPreview(QFrame):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName("card")
        self.dialog = None
        self.selector = window.launch_links.selector
        self.selector.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.selector.setItemText(0, "Select pointer…")
        for i in range(1, self.selector.count()):
            self.selector.setItemText(i, f"GS{i} · Away {i}")
        self.selector.currentIndexChanged.connect(self.refresh)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 6)
        layout.setSpacing(3)
        header = QHBoxLayout()
        header.addWidget(label("ANTENNA", "section"))
        header.addWidget(self.selector, 1)
        layout.addLayout(header)
        body = QHBoxLayout()
        self.mount = window.mount
        self.mount.display_padding = 4
        self.mount.setMinimumSize(0, 0)
        body.addWidget(self.mount, 4)
        info = QVBoxLayout()
        info.setSpacing(3)
        self.owner = label("", "section")
        self.caption = window.remote_pointer_caption
        self.caption.setMinimumWidth(0)
        self.caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        info.addWidget(self.owner)
        info.addWidget(self.caption)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.take = button("Take control", lambda: self.command("take"))
        self.controls = button("Controls…", self.open_controls, True)
        self.release = button("Return", lambda: self.command("release"))
        for control in (self.take, self.controls, self.release):
            actions.addWidget(control)
        info.addLayout(actions)
        body.addLayout(info, 6)
        layout.addLayout(body, 1)
        self.refresh()

    def link(self):
        bridge = self.window.station_network
        return bridge.base_pointer if bridge else None

    def command(self, action, angles=None, target=None):
        link = self.link()
        if not link:
            return
        self.window.guard(lambda: link.command(action, angles, target=target or self.displayed_target))
        self.refresh()

    def open_controls(self):
        link = self.link()
        if not link or not link.controlled:
            return
        if self.dialog is None or self.dialog.target != link.target:
            if self.dialog:
                self.dialog.deleteLater()
            self.dialog = PointerControls(self, link)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def refresh(self):
        link = self.link()
        station = self.window.controller.selected_away_station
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
            caption = (f"{source} · AZ {pose[0]:.1f}°  EL {pose[1]:.1f}°" if pose
                       else "Target unavailable")
            if not link.available:
                caption += " · Connect Away to Base"
            elif link.error:
                caption = link.error
        self.owner.setText(owner)
        color = COLORS["gold" if requested else "accent" if controlled else "text"]
        self.owner.setStyleSheet(f"color: {color};")
        self.caption.setText(caption)
        self.take.setVisible(not controlled)
        self.take.setEnabled(bool(target and link.available and not link.pending))
        self.take.setText("Waiting…" if target and link.pending else "Take control")
        self.controls.setVisible(controlled)
        self.release.setVisible(controlled)
        self.release.setToolTip(f"Return control to {name}")
        if self.dialog and self.dialog.isVisible():
            self.dialog.refresh(link)
