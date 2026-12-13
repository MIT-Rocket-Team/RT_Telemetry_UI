"""Launch and antenna location entry with offline coordinate conversion."""

import math
from dataclasses import replace
from PySide6.QtCore import QSignalBlocker, Signal, Qt
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QFormLayout,
    QStackedWidget,
    QDoubleSpinBox,
    QLineEdit,
    QLabel,
    QSizePolicy,
)
from openlocationcode import openlocationcode as olc
from .location import (
    Location, coordinates, decode_mgrs, decode_plus_code, encode_mgrs, encode_plus_code, pointer_from_launch,
)
from .domain import to_enu
from .site_presets import LAUNCH_MGRS, STATION_MGRS
from .widgets import ComboBox as QComboBox


class StationCoordinates(QWidget):
    """Base edits the pad. Away edits the center of its antenna turntable."""

    def __init__(self, window):
        super().__init__(window)
        self.station_window = window
        station = window.profile.station
        self.base = station == "base"
        self.name = "Launch pad" if self.base else f"GS{station[-1]} table center"
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        title = QLabel(self.name)
        title.setObjectName("eyebrow")
        row.addWidget(title)
        self.format = QComboBox()
        self.format.addItem("MGRS", "mgrs")
        self.format.addItem("Lat/Lon", "latlon")
        self.format.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMaximumWidth(320 + title.sizeHint().width())
        self.format.setAccessibleName(f"{self.name} coordinate format")
        self.field = QLineEdit()
        self.field.setMaxLength(80)
        self.field.setAccessibleName(f"{self.name} coordinates")
        self.field.setMinimumWidth(155)
        self.field.setMaximumWidth(240)
        self.field.setToolTip(f"{self.name} position · Enter to apply · Esc to undo")
        row.addWidget(self.format)
        row.addWidget(self.field, 1)
        self.format.currentIndexChanged.connect(self.change_format)
        self.field.returnPressed.connect(self.apply)
        self.field.textEdited.connect(self.edited)
        cancel = QShortcut(Qt.Key.Key_Escape, self.field)
        cancel.setContext(Qt.ShortcutContext.WidgetShortcut)
        cancel.activated.connect(self.reset)
        self.reset()

    def current_point(self):
        m = self.station_window.controller.mission
        if self.base:
            if m.site_configured:
                code = m.launch_location_code if m.launch_location_format == "mgrs" else ""
                return Location(m.latitude, m.longitude, code)
        elif m.pointer_site_configured:
            code = m.pointer_location_code if m.pointer_location_format == "mgrs" else ""
            return Location(m.pointer_latitude, m.pointer_longitude, code)
        return None

    def refresh(self):
        c = self.station_window.controller
        self.setEnabled(c.recorder is None and c.mode != "REPLAY")
        if self.current_point() != self.saved:
            self.reset()

    def reset(self):
        self.saved = self.current_point()
        self.draft = self.saved
        self.show_point()

    def show_point(self):
        self.kind = self.format.currentData()
        mgrs = self.kind == "mgrs"
        self.field.setPlaceholderText("Enter MGRS" if mgrs else "latitude, longitude")
        point = self.draft
        text = ""
        if point:
            text = ((point.code or encode_mgrs(point.latitude, point.longitude)) if mgrs
                    else f"{point.latitude:.7f}, {point.longitude:.7f}")
        self.rendered = text
        self.field.setText(text)
        self.field.setCursorPosition(0)
        self.field.setStyleSheet("" if self.saved == point else "border: 1px solid #e8b555")

    def edited(self):
        self.field.setStyleSheet("border: 1px solid #e8b555")

    def read_point(self):
        if self.field.text() == self.rendered:
            return self.draft
        text = self.field.text().strip()
        if self.kind == "mgrs":
            return decode_mgrs(text)
        parts = text.split(",") if "," in text else text.split()
        try:
            lat, lon = map(float, parts)
        except ValueError:
            raise ValueError("Enter decimal latitude and longitude, for example 42.7032, -77.1900.") from None
        return coordinates(lat, lon)

    def error(self, message):
        self.field.setStyleSheet("border: 1px solid #f06464")
        self.station_window.statusBar().showMessage(str(message), 8000)
        self.field.setFocus()

    def change_format(self):
        try:
            self.draft = self.read_point()
        except ValueError as exc:
            with QSignalBlocker(self.format):
                self.format.setCurrentIndex(self.format.findData(self.kind))
            self.error(exc)
            return
        self.show_point()

    def apply(self):
        window = self.station_window
        c = window.controller
        if c.recorder is not None or c.mode == "REPLAY" or self.saved != self.current_point():
            self.reset()
            return
        try:
            point = self.read_point()
            if point is None or point == self.saved:
                self.reset()
                return
            if self.base:
                updated = replace(c.mission, latitude=point.latitude, longitude=point.longitude,
                                  launch_location_code=point.code, launch_site_name="", site_configured=True,
                                  launch_location_format="mgrs" if point.code else "latlon")
            else:
                updated = replace(c.mission, pointer_latitude=point.latitude, pointer_longitude=point.longitude,
                                  pointer_location_code=point.code, pointer_site_name="", pointer_site_configured=True,
                                  pointer_location_format="mgrs" if point.code else "latlon")
            updated.validate()
        except ValueError as exc:
            self.error(exc)
            return
        if self.base:
            # Existing local track samples use the previous launch origin.
            c.track.clear()
        elif c.tracking or c.virtual_pointer:
            c.hold("Station coordinates changed")
        c.mission = updated
        if not self.base and window.station_network:
            window.station_network.publish_local_location()
        self.reset()
        c.changed.emit()
        window.statusBar().showMessage(f"{self.name} coordinates updated", 3500)


class LaunchLocation(QWidget):
    preset_selected = Signal()

    def __init__(self, mission, parent=None):
        super().__init__(parent)
        self._location = coordinates(mission.latitude, mission.longitude)
        self._editing = False
        self._filling = True
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.preset = QComboBox()
        self.preset.addItem("Custom launch site", "")
        for site, code in LAUNCH_MGRS.items():
            self.preset.addItem(f"{site} · {code}", site)
        self.preset.setAccessibleName("Launch site preset")
        self.preset.setCurrentIndex(max(0, self.preset.findData(mission.launch_site_name)))
        root.addWidget(self.preset)
        note = QLabel("Site presets set coordinates only. Set launch elevations separately below.")
        note.setWordWrap(True)
        root.addWidget(note)
        self.format = QComboBox()
        for title, key in [("Latitude / longitude", "latlon"), ("MGRS", "mgrs"), ("Plus Code", "pluscode")]:
            self.format.addItem(title, key)
        self.format.setAccessibleName("Launch location coordinate format")
        root.addWidget(self.format)
        self.pages = QStackedWidget()
        root.addWidget(self.pages)
        page = QWidget()
        form = QFormLayout(page)
        self.latitude = self.number(-90, 90, "Launch latitude in degrees")
        self.longitude = self.number(-180, 180, "Launch longitude in degrees")
        form.addRow("Latitude (°)", self.latitude)
        form.addRow("Longitude (°)", self.longitude)
        self.pages.addWidget(page)
        page = QWidget()
        form = QFormLayout(page)
        self.mgrs = QLineEdit()
        self.mgrs.setPlaceholderText("e.g. 19T CG 27554 91778")
        self.mgrs.setAccessibleName("Launch MGRS coordinate")
        self.mgrs.setMaxLength(80)
        form.addRow("MGRS", self.mgrs)
        self.pages.addWidget(page)
        page = QWidget()
        form = QFormLayout(page)
        self.plus_code = QLineEdit()
        self.plus_code.setPlaceholderText("e.g. 87JC9W64+4C")
        self.plus_code.setAccessibleName("Launch Plus Code")
        self.plus_code.setMaxLength(80)
        form.addRow("Plus Code", self.plus_code)
        self.reference = QWidget()
        ref_form = QFormLayout(self.reference)
        ref_form.setContentsMargins(0, 0, 0, 0)
        self.reference_lat = QLineEdit(str(mission.latitude) if mission.site_configured else "")
        self.reference_lon = QLineEdit(str(mission.longitude) if mission.site_configured else "")
        self.reference_lat.setPlaceholderText("Nearby latitude, decimal degrees")
        self.reference_lon.setPlaceholderText("Nearby longitude, decimal degrees")
        ref_form.addRow("Nearby latitude (°)", self.reference_lat)
        ref_form.addRow("Nearby longitude (°)", self.reference_lon)
        form.addRow(self.reference)
        help_text = QLabel("Full codes work directly. A short code needs a nearby reference location.")
        help_text.setWordWrap(True)
        form.addRow(help_text)
        self.pages.addWidget(page)
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setAccessibleName("Resolved launch latitude and longitude")
        root.addWidget(self.preview)
        for field in (self.latitude, self.longitude):
            field.valueChanged.connect(self.edited)
        for field in (self.mgrs, self.plus_code, self.reference_lat, self.reference_lon):
            field.textChanged.connect(self.edited)
        self.format.currentIndexChanged.connect(self.change_format)
        self.format.setCurrentIndex(max(0, self.format.findData(mission.launch_location_format)))
        self.change_format()
        if mission.launch_location_code and self.format.currentData() != "latlon":
            # Canonical saved latitude/longitude is authoritative; code is entry provenance.
            field = self.mgrs if self.format.currentData() == "mgrs" else self.plus_code
            self._filling = True
            field.setText(mission.launch_location_code)
            self._location = Location(mission.latitude, mission.longitude, mission.launch_location_code)
            self._filling = False
        self.update_preview()
        self.preset.currentIndexChanged.connect(self.choose_preset)

    def choose_preset(self):
        code = LAUNCH_MGRS.get(self.preset.currentData())
        if not code:
            return
        self._location = decode_mgrs(code)
        self.format.setCurrentIndex(self.format.findData("mgrs"))
        self.change_format()
        self._filling = True
        self.mgrs.setText(code)
        self._location = decode_mgrs(code)
        self._editing = False
        self._filling = False
        self.update_preview()
        self.preset_selected.emit()

    def number(self, low, high, name):
        field = QDoubleSpinBox()
        field.setDecimals(7)
        field.setRange(low, high)
        field.setAccessibleName(name)
        return field

    def change_format(self):
        self._filling = True
        self.pages.setCurrentIndex(self.format.currentIndex())
        lat, lon = self._location.latitude, self._location.longitude
        self.latitude.setValue(lat)
        self.longitude.setValue(lon)
        kind = self.format.currentData()
        code = (
            encode_mgrs(lat, lon)
            if kind == "mgrs"
            else encode_plus_code(lat, lon)
            if kind == "pluscode"
            else ""
        )
        if kind == "mgrs":
            code = LAUNCH_MGRS.get(self.preset.currentData(), code)
            self.mgrs.setText(code)
        elif kind == "pluscode":
            self.plus_code.setText(code)
        self._location = Location(lat, lon, code)
        self._editing = False
        self._filling = False
        self.update_preview()

    def edited(self):
        if not self._filling:
            self.preset.setCurrentIndex(0)
            self._editing = True
            self.update_preview()

    def value(self):
        if not self._editing:
            return self._location
        kind = self.format.currentData()
        if kind == "latlon":
            return coordinates(self.latitude.value(), self.longitude.value())
        if kind == "mgrs":
            return decode_mgrs(self.mgrs.text())
        reference = None
        if olc.isShort(self.plus_code.text().strip().upper()):
            try:
                reference = (float(self.reference_lat.text()), float(self.reference_lon.text()))
            except ValueError as exc:
                raise ValueError(
                    "Enter a nearby reference latitude and longitude for this short Plus Code."
                ) from exc
        return decode_plus_code(self.plus_code.text(), reference)

    def update_preview(self):
        self.reference.setVisible(olc.isShort(self.plus_code.text().strip().upper()))
        try:
            value = self.value()
        except ValueError as exc:
            self.preview.setText(str(exc))
            return
        self._location = value
        self.preview.setText(f"Launch site: {value.latitude:.7f}°, {value.longitude:.7f}°\n{value.note}")


class LocationPages(QStackedWidget):
    def sizeHint(self):
        return self.currentWidget().sizeHint()

    def minimumSizeHint(self):
        return self.currentWidget().minimumSizeHint()


class PointerLocation(QWidget):
    """Antenna entry; relative offsets follow the current mission launch origin."""

    preset_selected = Signal()

    def __init__(self, mission, launch_origin, parent=None, *, station=None):
        super().__init__(parent)
        self.launch_origin = launch_origin
        self._location = coordinates(mission.pointer_latitude, mission.pointer_longitude)
        self._kind = mission.pointer_location_format
        self._has_location = mission.pointer_site_configured
        self._editing = False
        self._filling = True
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.preset = QComboBox()
        self.preset.setAccessibleName("Antenna station location preset")
        self.station = station
        root.addWidget(self.preset)
        self.preset_note = QLabel()
        self.preset_note.setWordWrap(True)
        root.addWidget(self.preset_note)
        self.set_launch_site(mission.launch_site_name)
        if self.preset.isEnabled():
            self.preset.setCurrentIndex(max(0, self.preset.findData(mission.pointer_site_name)))
        self.format = QComboBox()
        for title, key in [("Latitude / longitude", "latlon"), ("MGRS", "mgrs"), ("Relative to launch", "relative")]:
            self.format.addItem(title, key)
        self.format.setAccessibleName("Antenna location coordinate format")
        self.format.setCurrentIndex(self.format.findData(self._kind))
        root.addWidget(self.format)
        self.pages = LocationPages()
        self.pages.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root.addWidget(self.pages)
        page = QWidget()
        form = QFormLayout(page)
        self.latitude = self.number(-90, 90, 7, mission.pointer_latitude)
        self.longitude = self.number(-180, 180, 7, mission.pointer_longitude)
        form.addRow("Latitude (°)", self.latitude)
        form.addRow("Longitude (°)", self.longitude)
        self.pages.addWidget(page)
        page = QWidget()
        form = QFormLayout(page)
        self.mgrs = QLineEdit(mission.pointer_location_code or encode_mgrs(
            mission.pointer_latitude, mission.pointer_longitude
        ))
        self.mgrs.setMaxLength(80)
        self.mgrs.setPlaceholderText("e.g. 18T UN 20615 30290")
        self.mgrs.setAccessibleName("Antenna MGRS coordinate")
        form.addRow("MGRS", self.mgrs)
        self.pages.addWidget(page)
        page = QWidget()
        form = QFormLayout(page)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.heading = self.number(0, 360, 3, mission.pointer_launch_heading)
        self.distance = self.number(0, 100_000, 2, mission.pointer_launch_distance)
        self.height_difference = self.number(-10000, 10000, 2, mission.pointer_height_difference)
        form.addRow("Heading: antenna → launch pad (° true)", self.heading)
        form.addRow("Horizontal distance to launch pad (m)", self.distance)
        form.addRow("Antenna altitude − launch altitude (m)", self.height_difference)
        note = QLabel("0° points north, 90° east. Positive height means the antenna is above the launch site. The rocket position here is its launch-pad position.")
        note.setWordWrap(True)
        form.addRow(note)
        self.pages.addWidget(page)
        self.absolute_height = QWidget()
        form = QFormLayout(self.absolute_height)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.altitude = self.number(-10000, 20000, 2, mission.pointer_altitude)
        form.addRow("Antenna altitude, WGS84 ellipsoid (m)", self.altitude)
        root.addWidget(self.absolute_height)
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setAccessibleName("Resolved antenna coordinates and altitude")
        root.addWidget(self.preview)
        for field in (self.latitude, self.longitude):
            field.valueChanged.connect(self.edited)
        self.mgrs.textChanged.connect(self.edited)
        for field in (self.altitude, self.heading, self.distance, self.height_difference):
            field.valueChanged.connect(self.update_preview)
        self.format.currentIndexChanged.connect(self.change_format)
        if mission.pointer_location_code and self._kind == "mgrs":
            self._location = Location(mission.pointer_latitude, mission.pointer_longitude, mission.pointer_location_code)
        self._filling = False
        self.show_page()
        self.update_preview()
        self.preset.currentIndexChanged.connect(self.choose_preset)

    def set_launch_site(self, site):
        # Refresh the choices without relocating a manually entered or saved station.
        self.station_codes = STATION_MGRS.get(site, STATION_MGRS["URRG"])
        with QSignalBlocker(self.preset):
            self.preset.clear()
            self.preset.addItem("Custom station location", "")
            for key, code in self.station_codes.items():
                name = "Launch station" if key == "base" else f"Away {key[-1]}"
                if site == "FAR":
                    name = ("Launch marker" if key == "base" else name) + " (estimated)"
                current = " · this station" if key == self.station else ""
                prefix = site if site in STATION_MGRS else "URRG"
                self.preset.addItem(f"{prefix} {name} · {code}{current}", f"{prefix}:{key}")
        self.preset.setEnabled(site in STATION_MGRS)
        self.preset_note.setText(
            "Estimated from Iris CDR slide 380. Verify the position and set antenna altitude separately."
            if site == "FAR" else "URRG presets set coordinates only. Set antenna altitude below."
            if site == "URRG" else "Select a launch site preset to use its station locations."
        )

    def choose_preset(self):
        key = self.preset.currentData()
        if self._filling or not key or not self.preset.isEnabled():
            return
        try:
            _, altitude = self.value()
        except ValueError:
            altitude = self.altitude.value()
        point = decode_mgrs(self.station_codes[key.split(":")[1]])
        self._filling = True
        self._kind = "mgrs"
        blocked = self.format.blockSignals(True)
        self.format.setCurrentIndex(self.format.findData(self._kind))
        self.format.blockSignals(blocked)
        self.latitude.setValue(point.latitude)
        self.longitude.setValue(point.longitude)
        self.mgrs.setText(point.code)
        self.altitude.setValue(altitude)
        self._location = point
        self._editing = False
        self._has_location = True
        self._filling = False
        self.show_page()
        self.update_preview()
        self.preset_selected.emit()

    @staticmethod
    def number(low, high, decimals, value):
        field = QDoubleSpinBox()
        field.setDecimals(decimals)
        field.setRange(low, high)
        field.setValue(value)
        return field

    def value(self):
        if self._kind == "relative":
            return pointer_from_launch(
                self.launch_origin(), self.heading.value(), self.distance.value(), self.height_difference.value()
            )
        point = self._location
        if self._editing:
            point = (decode_mgrs(self.mgrs.text()) if self._kind == "mgrs"
                     else coordinates(self.latitude.value(), self.longitude.value()))
        return point, self.altitude.value()

    def edited(self):
        if not self._filling:
            self.preset.setCurrentIndex(0)
            self._editing = True
            self._has_location = True
            self.update_preview()

    def show_page(self):
        self.pages.setCurrentIndex(self.format.currentIndex())
        self.pages.updateGeometry()
        self.absolute_height.setVisible(self._kind != "relative")

    def change_format(self):
        try:
            point, altitude = self.value()
        except ValueError:
            point, altitude = self._location, self.altitude.value()
        self._filling = True
        self._kind = self.format.currentData()
        if self._kind == "relative":
            self.preset.setCurrentIndex(0)
        self.latitude.setValue(point.latitude)
        self.longitude.setValue(point.longitude)
        self.altitude.setValue(altitude)
        code = encode_mgrs(point.latitude, point.longitude) if self._kind == "mgrs" else ""
        if self._kind == "mgrs" and self.preset.currentData():
            # Preserve the supplied grid reference across display-format changes.
            # Re-encoding a point on a grid boundary can round into its neighbor.
            code = self.station_codes[self.preset.currentData().split(":")[1]]
        self.mgrs.setText(code)
        if self._kind == "relative" and self._has_location:
            try:
                launch = self.launch_origin()
            except ValueError:
                pass  # Show the missing-origin explanation until the launch site is set.
            else:
                east, north, _ = to_enu(*launch, (point.latitude, point.longitude, altitude))
                if math.hypot(east, north) <= 100_000 and abs(altitude - launch[2]) <= 10000:
                    self.heading.setValue(math.degrees(math.atan2(east, north)) % 360)
                    self.distance.setValue(math.hypot(east, north))
                    self.height_difference.setValue(altitude - launch[2])
        self._location = Location(point.latitude, point.longitude, code)
        self._editing = False
        self._filling = False
        self.show_page()
        self.update_preview()

    def update_preview(self):
        if self._filling:
            return
        try:
            point, altitude = self.value()
        except ValueError as exc:
            self.preview.setText(str(exc))
            return
        self._location = point
        self.preview.setText(
            f"Antenna: {point.latitude:.7f}°, {point.longitude:.7f}°\n"
            f"{altitude:.2f} m ellipsoid · {point.note}"
        )

    def apply(self, mission):
        point, altitude = self.value()
        mission.pointer_latitude, mission.pointer_longitude = point.latitude, point.longitude
        mission.pointer_altitude = altitude
        mission.pointer_location_format = self._kind
        mission.pointer_location_code = point.code
        mission.pointer_site_name = self.preset.currentData()
        mission.pointer_launch_heading = self.heading.value()
        mission.pointer_launch_distance = self.distance.value()
        mission.pointer_height_difference = self.height_difference.value()
