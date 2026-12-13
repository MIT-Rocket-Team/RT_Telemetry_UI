"""Real HTTP station configuration crossing the Qt application boundary."""
import json
import socket
import urllib.request
import uuid

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from rocket_gnc_monitor.network_bridge import network_configuration
from rocket_gnc_monitor.station_profile import StationProfile
from rocket_gnc_monitor.station_workspace import StationWindow
from rocket_gnc_monitor.trajectory import Trajectory
from rocket_gnc_monitor.virtual_pointer import VIRTUAL_POINTER_DEVICE


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture
def linked_windows(qtbot, tmp_path):
    mission = str(uuid.uuid4())
    windows = []
    for name, profile in (("base", StationProfile()), ("away", StationProfile(station="away1"))):
        directory = tmp_path / name
        config = network_configuration(directory, mission_id=mission, network_bind_host="127.0.0.1",
                                       network_port=free_port(), network_discovery=False)
        window = StationWindow(directory, profile=profile, auto_place=False, network_config=config)
        qtbot.addWidget(window)
        window.show()
        windows.append(window)
    base, away = windows
    qtbot.waitUntil(lambda: all(window.station_network.runtime.state == "LISTENING" for window in windows), timeout=5000)
    base.station_network.runtime.add_endpoint(away.station_network.runtime.local_endpoint)
    away.station_network.runtime.add_endpoint(base.station_network.runtime.local_endpoint)
    qtbot.waitUntil(lambda: all(any(peer["synchronized"] for peer in window.station_network.peers) for window in windows), timeout=5000)
    yield base, away
    replacement = getattr(QApplication.instance(), "station_window", None)
    if replacement is not None and replacement not in windows:
        replacement.close()
        QApplication.instance().station_window = None
    for window in reversed(windows):
        window.close()


def test_station_messages_restrict_away_replies_and_confirm_receipt(qtbot, linked_windows):
    base, away = linked_windows
    base.workspace_messages.click()
    dialog = base.messages_dialog
    qtbot.waitUntil(dialog.boxes["gs1"].isEnabled)
    assert not dialog.boxes["gs2"].isEnabled()
    dialog.draft.setText("Confirm <GS1> network check")
    assert not dialog.send_button.isEnabled()
    dialog.boxes["gs1"].click()
    dialog.send_button.click()
    qtbot.waitUntil(lambda: "Delivered" in dialog.thread.toPlainText())
    assert "1" in away.workspace_messages.text()
    away.workspace_messages.click()
    reply = away.messages_dialog
    assert not reply.boxes and reply.selected() == {"launch"}
    assert "Confirm <GS1> network check" in reply.thread.toPlainText()
    with pytest.raises(ValueError):
        away.station_network.messages.send({"gs2"}, "Invalid target")
    reply.draft.setText("Confirmed")
    reply.send_button.click()
    qtbot.waitUntil(lambda: "Confirmed" in dialog.thread.toPlainText())
    qtbot.waitUntil(lambda: "Delivered" in reply.thread.toPlainText())
    base.station_network.leave_mission()
    qtbot.waitUntil(lambda: not dialog.thread.toPlainText())
    assert not dialog.send_button.isEnabled()


def test_pointer_handoff_over_live_subscriptions(qtbot, linked_windows):
    base, away = linked_windows
    c = away.controller
    c.connect("pointer", VIRTUAL_POINTER_DEVICE)
    qtbot.waitUntil(lambda: c.pointer_connected)
    preview = base.pointer_preview
    preview.selector.setCurrentIndex(2)
    assert not preview.take.isEnabled()
    preview.selector.setCurrentIndex(1)
    qtbot.waitUntil(preview.take.isEnabled)
    assert "GS1" in preview.owner.text() and not c.pointer_remote
    preview.take.click()
    qtbot.waitUntil(preview.controls.isEnabled)
    qtbot.waitUntil(lambda: not away.point_button.isEnabled())
    assert c.pointer_remote and not preview.selector.isEnabled()
    with pytest.raises(ValueError, match="Base controls"):
        c.jog(5, 0)
    assert preview.controls.isVisible() and preview.controls.window() is base
    assert preview.owner.y() < preview.mount.y()
    assert preview.controls.x() > preview.mount.x()
    assert preview.release.styleSheet() == preview.take.styleSheet() == base.rocket_panel.buttons["advance_state"].styleSheet()
    preview.controls.azimuth.setValue(35)
    preview.controls.elevation.setValue(12)
    preview.controls.send.click()
    qtbot.waitUntil(lambda: base.station_network.base_pointer.pose == [35, 12])
    assert c.virtual_pointer.pose == (35, 12)
    assert base.mount.isVisible() and base.mount.azimuth == 35
    away.request_control.click()
    qtbot.waitUntil(lambda: "requests control" in preview.owner.text())
    assert c.pointer_remote
    preview.release.click()
    qtbot.waitUntil(lambda: away.point_button.isEnabled() and preview.take.isEnabled())
    assert not preview.controls.isEnabled() and not c.pointer_remote
    preview.take.click()
    qtbot.waitUntil(preview.controls.isEnabled)
    assert preview.controls.azimuth.value() == 35 and preview.controls.elevation.value() == 12
    base.station_network.leave_mission()
    qtbot.waitUntil(lambda: not c.pointer_remote, timeout=5000)
    qtbot.waitUntil(lambda: not base.mount.isVisible())
    assert not c.tracking


def test_remote_direction_pad_and_shortcuts_follow_ownership(qtbot, linked_windows):
    base, away = linked_windows
    c = away.controller
    c.connect("pointer", VIRTUAL_POINTER_DEVICE)
    panel = base.pointer_preview
    controls = panel.controls
    panel.selector.setCurrentIndex(1)
    qtbot.waitUntil(panel.take.isEnabled)
    assert not any(a.isEnabled() for a in controls.shortcuts.values())
    panel.take.click()
    qtbot.waitUntil(controls.jogs["right"].isEnabled)
    base.activateWindow()
    qtbot.waitUntil(base.isActiveWindow)
    for buttons, zero in ((controls.jogs, controls.zero), (away.jog_buttons, away.zero_button)):
        center = zero.geometry().center()
        assert buttons["up"].geometry().center().y() < center.y() < buttons["down"].geometry().center().y()
        assert buttons["left"].geometry().center().x() < center.x() < buttons["right"].geometry().center().x()
    assert controls.azimuth.lineEdit().width() > 30
    assert panel.window() is base
    QTest.keyClick(controls.send, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
    assert not base.station_network.base_pointer.pending
    keypad = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.KeypadModifier
    controls.azimuth.setFocus()
    QTest.keyClick(controls.azimuth, Qt.Key.Key_Right, keypad)
    qtbot.waitUntil(lambda: base.station_network.base_pointer.pose == [5, 0])
    controls.send.setFocus()
    QTest.keyClick(controls.send, Qt.Key.Key_Left)
    qtbot.waitUntil(lambda: base.station_network.base_pointer.pose == [0, 0])
    assert controls.track.isVisible() and not controls.track.isEnabled()
    assert "trajectory" in controls.track.toolTip() or "location" in controls.track.toolTip()
    for direction, expected in (("up", [0, 5]), ("right", [5, 5]), ("down", [5, 0]), ("left", [0, 0])):
        controls.jogs[direction].click()
        assert not controls.shortcuts[direction].isEnabled()
        qtbot.waitUntil(lambda: base.station_network.base_pointer.pose == expected)
    for direction, expected in (("up", [0, 5]), ("right", [5, 5]), ("left", [0, 5]),
                                ("down", [0, 0]), ("right", [5, 0]), ("zero", [0, 0])):
        shortcut = away.legacy_actions[direction].shortcut()
        assert controls.shortcuts[direction].shortcut() == shortcut
        target = controls.azimuth if direction == "left" else base
        target.setFocus()
        QTest.keySequence(target, shortcut)
        qtbot.waitUntil(lambda: base.station_network.base_pointer.pose == expected, timeout=3500)
    panel.release.click()
    qtbot.waitUntil(panel.take.isEnabled)
    assert not any(a.isEnabled() for a in controls.shortcuts.values())
    QTest.keySequence(base, controls.shortcuts["up"].shortcut())
    QTest.keyClick(base, Qt.Key.Key_Up)
    qtbot.wait(250)
    assert c.virtual_pointer.target == (0, 0)
    away.activateWindow()
    qtbot.waitUntil(away.isActiveWindow)
    away.azimuth.setFocus()
    QTest.keyClick(away.azimuth, Qt.Key.Key_Right)
    assert c.virtual_pointer.commands.empty()
    QTest.keyClick(away.azimuth, Qt.Key.Key_Right, keypad)
    qtbot.waitUntil(lambda: c.virtual_pointer.pose == (5, 0))
    away.point_button.setFocus()
    QTest.keyClick(away.point_button, Qt.Key.Key_Left)
    qtbot.waitUntil(lambda: c.virtual_pointer.pose == (0, 0))


@pytest.mark.parametrize("remote", [False, True])
def test_held_arrow_repeats_without_os_repeat_and_stops_on_release(qtbot, linked_windows, remote):
    base, away = linked_windows
    c = away.controller
    c.connect("pointer", VIRTUAL_POINTER_DEVICE)
    window = base if remote else away
    if remote:
        panel = base.pointer_preview
        panel.selector.setCurrentIndex(1)
        qtbot.waitUntil(panel.take.isEnabled)
        panel.take.click()
        qtbot.waitUntil(panel.controls.jogs["right"].isEnabled)
    else:
        qtbot.waitUntil(away.legacy_actions["right"].isEnabled)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    ctrl, right = Qt.KeyboardModifier.ControlModifier, Qt.Key.Key_Right
    def send(kind, key=right, repeat=False):
        QApplication.sendEvent(window, QKeyEvent(kind, key, ctrl, "", repeat, 1))
    send(QEvent.Type.KeyPress)
    send(QEvent.Type.KeyRelease, repeat=True)
    send(QEvent.Type.KeyPress, repeat=True)
    qtbot.waitUntil(lambda: c.virtual_pointer.pose[0] >= 10, timeout=2500)
    send(QEvent.Type.KeyRelease, Qt.Key.Key_Control if remote else right)
    assert not window._arrow_timer.isActive()
    qtbot.wait(400)
    stopped = c.virtual_pointer.pose
    qtbot.wait(300)
    assert c.virtual_pointer.pose == stopped
    send(QEvent.Type.KeyPress)
    QApplication.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
    assert not window._arrow_timer.isActive()


def test_remote_virtual_track_hold_rewind_and_seek(qtbot, linked_windows):
    base, away = linked_windows
    c = away.controller
    c.mission.pointer_site_configured = True
    c.mission.pointer_latitude, c.mission.pointer_longitude, c.mission.pointer_altitude = 42.699, -77.201, 195
    c.reference = Trajectory([[0, 0, 0, 0], [5, 100, 200, 500], [10, 300, 400, 1000]],
                             dict(schema_version=1, frame="ENU", units="m,s", altitude_datum="launch_relative",
                                  origin=[42.7, -77.2, 200], name="Demo"))
    c.connect("pointer", VIRTUAL_POINTER_DEVICE)
    panel = base.pointer_preview
    controls = panel.controls
    panel.selector.setCurrentIndex(1)
    qtbot.waitUntil(panel.take.isEnabled)
    panel.take.click()
    qtbot.waitUntil(controls.track.isEnabled)
    qtbot.waitUntil(lambda: controls.playback.isVisible() and not controls.geometry().intersects(controls.playback.geometry()))
    controls.track.click()
    qtbot.waitUntil(lambda: c.virtual_flight is not None and c.virtual_flight.time > .4)
    assert c.virtual_flight.playing and not c.tracking
    controls.hold.click()
    qtbot.waitUntil(lambda: not c.virtual_flight.playing and controls.track.isEnabled())
    controls.time.setValue(5000)
    qtbot.waitUntil(lambda: c.virtual_flight.time == 5 and controls.track.isEnabled())
    controls.speed.activated.emit(controls.speed.findData(2))
    qtbot.waitUntil(lambda: c.virtual_flight.speed == 2 and controls.track.isEnabled())
    controls.rewind.click()
    qtbot.waitUntil(lambda: c.virtual_flight.time == 0 and controls.track.isEnabled())
    controls.track.click()
    qtbot.waitUntil(lambda: c.virtual_flight.playing)
    panel.release.click()
    qtbot.waitUntil(lambda: not c.pointer_remote and not controls.playback.isVisible())
    assert not c.virtual_flight.playing


def location(format="mgrs"):
    return dict(lat_deg=42.703, lon_deg=-77.194, alt_m=287.5, alt_datum="wgs84_ellipsoid",
                label="URRG test station", coordinate_input=dict(format=format,
                    code="18TUN2291333237" if format == "mgrs" else "87J4PR34+6C" if format == "pluscode" else "42.703, -77.194"))


def read_result(endpoint, request_id):
    with urllib.request.urlopen(endpoint + "/api/v1/configuration?request_id=" + request_id, timeout=3) as response:
        return json.loads(response.read(65536))


@pytest.mark.parametrize("coordinate_format", ["latlon", "mgrs", "pluscode"])
def test_base_sets_away_location_with_applied_ack_without_faking_hardware(linked_windows, qtbot, coordinate_format):
    base, away = linked_windows
    replies = []
    base.station_network.configuration_finished.connect(lambda request_id, result: replies.append((request_id, result)))
    peer = next(peer for peer in base.station_network.peers if peer["info"]["node_id"] == away.station_network.runtime.node_id)
    request_id = base.station_network.request_remote_configuration(peer, "gs1", location(coordinate_format))
    qtbot.waitUntil(lambda: bool(replies), timeout=10000)
    assert replies[0][0] == request_id and replies[0][1]["ok"], replies
    mission = away.controller.mission
    assert mission.pointer_site_configured
    assert (mission.pointer_latitude, mission.pointer_longitude, mission.pointer_altitude) == (42.703, -77.194, 287.5)
    assert away.controller.latest is None
    assert away.controller.frozen_ground is None
    assert not away.controller.ground_connected and not away.controller.can_command
    assert not any(away.controller.workers.values())
    assert base.station_network.station_assignments[away.station_network.runtime.node_id] == "gs1"
    ack = read_result(peer["endpoint"], request_id)
    assert ack["state"] == "applied"
    assert ack["result"]["configuration"]["location"]["coordinate_input"]["format"] == coordinate_format
    assert ack["result"]["restart_required"] is False
    editor = away.site_coordinates
    qtbot.waitUntil(lambda: editor.saved is not None)
    if coordinate_format == "mgrs":
        assert editor.field.text() == "18TUN2291333237"
    editor.field.setText("18TUN2063730181")
    QTest.keyClick(editor.field, Qt.Key.Key_Return)
    with urllib.request.urlopen(peer["endpoint"] + "/api/v1/configuration", timeout=3) as response:
        current = json.loads(response.read(65536))["configuration"]["location"]
    assert current["coordinate_input"] == {"format": "mgrs", "code": "18TUN2063730181"}
    assert current["alt_m"] == 287.5


def test_renumber_restarts_identity_once_and_keeps_durable_result(linked_windows, qtbot):
    base, away = linked_windows
    old_runtime = away.station_network.runtime
    old_boot, node_id, address = old_runtime.boot_id, old_runtime.node_id, old_runtime.local_endpoint
    peer = next(peer for peer in base.station_network.peers if peer["info"]["node_id"] == node_id)
    replies = []
    base.station_network.configuration_finished.connect(lambda request_id, result: replies.append((request_id, result)))
    request_id = base.station_network.request_remote_configuration(peer, "gs4", location())
    qtbot.waitUntil(lambda: bool(replies), timeout=10000)
    assert replies[0][1]["ok"], replies
    qtbot.waitUntil(lambda: getattr(QApplication.instance(), "station_window", None) is not None, timeout=10000)
    replacement = QApplication.instance().station_window
    qtbot.addWidget(replacement)
    assert replacement is not away
    qtbot.waitUntil(lambda: replacement.station_network.runtime.state == "LISTENING", timeout=5000)
    assert replacement.profile.station == "away4"
    assert replacement.station_network.runtime.node_id == node_id
    assert replacement.station_network.runtime.boot_id != old_boot
    assert replacement.station_network.runtime.local_endpoint == address
    assert replacement.controller.mission.pointer_site_configured
    assert replacement.controller.mission.pointer_latitude == 42.703
    result = read_result(address, request_id)
    assert result["state"] == "applied" and result["result"]["restart_required"]
    assert result["result"]["configuration"]["station"] == "gs4"
    assert old_runtime.state == "STOPPED"


def test_message_notifications_only_for_new_incoming_messages(qtbot, linked_windows, monkeypatch):
    from rocket_gnc_monitor.station_messages import MessageAlerts
    base, away = linked_windows
    alerts = away.message_alerts
    desktop = []
    monkeypatch.setattr(QApplication, "applicationState", lambda: Qt.ApplicationState.ApplicationInactive)
    monkeypatch.setattr(MessageAlerts, "notify_desktop", lambda self, msg: desktop.append(msg.sender))
    base.station_network.messages.send({"gs1"}, "Confirm <GS1>")
    qtbot.waitUntil(alerts.isVisible)
    assert "Base" in alerts.sender.text() and alerts.preview.text() == "Confirm <GS1>"
    assert alerts.preview.textFormat() == Qt.TextFormat.PlainText
    assert not base.message_alerts.isVisible() and away.messages_dialog is None
    inbox = away.station_network.messages
    sender = next(iter(inbox.targets().values()))
    arrival = dict(kind="station.message", boot_id=sender["boot_id"],
                   payload=dict(id=inbox.latest_incoming.key, text="Confirm <GS1>"))
    inbox.receive(arrival, sender)
    inbox.receive(dict(arrival, payload=dict(id="a" * 32, text="\n")), sender)
    away.refresh_network_status()
    assert len(desktop) == 1 and inbox.unread == 1
    alerts.open_button.click()
    assert not alerts.isVisible() and away.messages_dialog.isVisible()
    assert "Confirm <GS1>" in away.messages_dialog.thread.toPlainText()
    away.messages_dialog.notifications.setChecked(False)
    away.messages_dialog.close()
    base.station_network.messages.send({"gs1"}, "Second")
    qtbot.waitUntil(lambda: inbox.latest_incoming.text == "Second")
    assert len(desktop) == 1 and not alerts.isVisible() and inbox.unread
    away.messages_dialog.notifications.setChecked(True)
    away.refresh_network_status()
    assert not alerts.isVisible()
    base.station_network.messages.send({"gs1"}, "Third")
    qtbot.waitUntil(alerts.isVisible)
    assert len(desktop) == 2
    away.station_network.leave_mission()
    qtbot.waitUntil(lambda: not alerts.isVisible())
    assert not alerts.timeout.isActive()


def test_background_alert_uses_sender_only_and_opens_inbox(qtbot, linked_windows, monkeypatch):
    from unittest.mock import Mock
    from rocket_gnc_monitor import station_messages

    base, away = linked_windows
    tray_type = Mock()
    tray = tray_type.return_value
    monkeypatch.setattr(station_messages, "QSystemTrayIcon", tray_type)
    monkeypatch.setattr(QApplication, "alert", Mock())
    monkeypatch.setattr(QApplication, "applicationState", lambda: Qt.ApplicationState.ApplicationInactive)
    base.station_network.messages.send({"gs1"}, "Message body stays in the app")
    qtbot.waitUntil(lambda: tray.showMessage.called)
    title, body, _, duration = tray.showMessage.call_args.args
    assert "Base" in title and "Message body" not in title + body and duration == 10000
    assert away.messages_dialog is None
    tray.messageClicked.connect.call_args.args[0]()
    assert away.messages_dialog.isVisible() and tray.hide.called
    assert "Message body" in away.messages_dialog.thread.toPlainText()
    qtbot.waitUntil(lambda: not away.station_network.messages.unread)
    monkeypatch.setattr(away.messages_dialog, "isActiveWindow", lambda: True)
    base.station_network.messages.send({"gs1"}, "Already reading")
    qtbot.waitUntil(lambda: "Already reading" in away.messages_dialog.thread.toPlainText())
    assert not away.message_alerts.isVisible() and tray.showMessage.call_count == 1
