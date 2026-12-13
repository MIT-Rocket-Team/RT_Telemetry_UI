import re
import uuid

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

from rocket_gnc_monitor.network import NetworkRuntime
from rocket_gnc_monitor.network.missions import make_invite, mission_code, read_invite
from rocket_gnc_monitor.network.protocol import validate_info
from rocket_gnc_monitor.network_ui import StationNetworkDialog
from rocket_gnc_monitor.station_profile import StationProfile
from rocket_gnc_monitor.station_workspace import StationWindow


def station(qtbot, directory, site, *, discovery=False):
    config = dict(network_bind_host="127.0.0.1", network_port=0, network_discovery=discovery,
                  mission_id=None, mission_simulation=True, peers=[])
    w = StationWindow(directory, profile=StationProfile(station=site), auto_place=False, network_config=config)
    qtbot.addWidget(w)
    b = w.station_network
    qtbot.waitUntil(lambda: b.runtime.state == "LISTENING")
    d = StationNetworkDialog(b, w)
    qtbot.addWidget(d)
    d.show()
    return w, b, d


def test_create_find_by_invite_join_and_leave(qtbot, tmp_path):
    bw, base, bd = station(qtbot, tmp_path / "base", "base")
    aw, away, ad = station(qtbot, tmp_path / "away", "away1")
    try:
        assert not ad.create.isVisible()
        with pytest.raises(ValueError, match="Base"):
            away.publish_mission("Pad test")
        bd.title.setText("Balius Pad Test")
        qtbot.mouseClick(bd.create, Qt.MouseButton.LeftButton)
        key = (base.runtime.mission_id, base.runtime.node_id)
        qtbot.waitUntil(lambda: base.runtime.state == "LISTENING")
        bd.refresh()
        qtbot.mouseClick(bd.copy, Qt.MouseButton.LeftButton)
        invite = QApplication.clipboard().text()
        mission, publisher, addresses = read_invite(invite)
        assert (mission, publisher) == key
        assert addresses == [base.runtime.local_endpoint]
        code = bd.code.text()
        assert code == mission_code(mission, publisher)
        # The URL alone must never join a different session at a recycled address.
        ad.invite.setText(make_invite(str(uuid.uuid4()), publisher, addresses))
        ad.find_invite()
        qtbot.waitUntil(lambda: key in away.published_missions())
        ad.refresh()
        assert not ad.join.isEnabled()
        ad.invite.setText(invite)
        ad.find_invite()
        qtbot.waitUntil(lambda: ad.join.isEnabled())
        assert "Balius Pad Test" in ad.nearby.currentText()
        qtbot.mouseClick(ad.join, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: any(p["state"] == "ONLINE" for p in base.peers), timeout=10000)
        qtbot.waitUntil(lambda: any(p["state"] == "ONLINE" for p in away.peers), timeout=10000)
        ad.refresh()
        assert "Connected to Base" in ad.membership.text()
        assert ad.code.text() == code and ad.code.isVisible()
        assert ad.mission_card.name.text() == "Balius Pad Test"
        assert ad.mission_card.count.text() == "2 / 10 connected"
        assert base.connected_computers() == away.connected_computers() == {("launch", "telem"), ("gs1", "telem")}
        assert bw.workspace_network.text() == aw.workspace_network.text() == "Mission: Balius Pad Test (2)"
        assert away.runtime.mission_id == mission
        assert not away.runtime.info().get("published_mission_title")
        bd.leave_mission()
        qtbot.waitUntil(lambda: key not in away.published_missions(), timeout=7000)
        ad.refresh()
        assert "Waiting for Base" in ad.membership.text()
        bd.reopen_mission()
        assert base.runtime.mission_id == mission
        assert bd.code.text() == code
        ad.leave_mission()
        assert away.runtime.mission_id is None
        assert not ad.mission_card.isVisible()
        assert aw.workspace_network.text() == "Missions…"
    finally:
        ad.close()
        bd.close()
        aw.close()
        bw.close()


def test_connected_computers_filter_duplicate_stale_and_unrelated_peers(qtbot, tmp_path):
    window, bridge, dialog = station(qtbot, tmp_path, "base")
    try:
        bridge.publish_mission("CCJM")
        qtbot.waitUntil(lambda: bridge.runtime.state == "LISTENING")
        info = bridge.runtime.info()
        online = dict(state="ONLINE", synchronized=True, info=info | dict(station="gs1"))
        bridge.peers = [
            online, online.copy(), online | dict(info=info | dict(role="video")),
            online | dict(info=info | dict(station="gs1", role="video")),
            online | dict(info=info | dict(station="gs2"), state="STALE"),
            online | dict(info=info | dict(station="gs2"), conflict=True),
            online | dict(info=info | dict(station="gs3"), synchronized=False),
            online | dict(info=info | dict(station="gs3", mission_id=str(uuid.uuid4()))),
            online | dict(info=info | dict(station="gs4", vehicle_mode="iris")),
            online | dict(info=info | dict(station="gs4", source_mode="replay")),
        ]
        assert bridge.connected_computers() == {("launch", "telem"), ("launch", "video"),
                                                ("gs1", "telem"), ("gs1", "video")}
    finally:
        dialog.close()
        window.close()


def test_mission_card_and_ten_rows_fit_without_scrolling(qtbot, tmp_path):
    window, bridge, dialog = station(qtbot, tmp_path, "base")
    try:
        label = next(item for item in dialog.findChildren(QLabel) if item.buddy() is dialog.join_code)
        centers = [w.mapTo(dialog, w.rect().center()).y() for w in (label, dialog.join_code)]
        assert abs(centers[0] - centers[1]) <= 1
        bridge.publish_mission("CCJM")
        qtbot.waitUntil(lambda: bridge.runtime.state == "LISTENING")
        bridge.timer.stop()
        bridge.peers = [
            dict(info=bridge.runtime.info() | dict(station=site, role=role), state="ONLINE",
                 synchronized=True, endpoint=f"http://127.0.0.1:{9000+i}")
            for i, (site, role) in enumerate(dialog.mission_card.indicators)
        ]
        dialog.refresh()
        QApplication.processEvents()
        assert dialog.mission_card.count.text() == "10 / 10 connected"
        assert dialog.copy_code.y() < dialog.copy.y() < dialog.leave.y()
        assert dialog.table.rowCount() == 10
        assert dialog.table.verticalScrollBar().maximum() == 0
        card = dialog.mission_card
        assert 0 < dialog.table.y() - card.mapTo(dialog, card.rect().bottomLeft()).y() <= 24
    finally:
        dialog.close()
        window.close()


def test_named_base_only_and_validation(tmp_path):
    mid = str(uuid.uuid4())
    publisher = NetworkRuntime(tmp_path, StationProfile(), mid, {})
    info = publisher.info() | {"published_mission_title": "Test"}
    assert validate_info(info) is info
    for change in ({"station": "gs1"}, {"mission_id": None}, {"published_mission_title": " "},
                   {"published_mission_title": "x"*65}, {"source_mode": "simulation"}):
        with pytest.raises(ValueError):
            validate_info(info | change)
    with pytest.raises(ValueError):
        read_invite("rtmission://join/invalid?base=no&address=bad")


def test_mission_code_is_stable_across_versions_and_unique_to_publisher():
    mission = "11111111-1111-4111-8111-111111111111"
    publisher = "22222222-2222-4222-8222-222222222222"
    assert mission_code(mission, publisher) == "NOMCTDL5"
    assert mission_code(mission, mission) != mission_code(mission, publisher)
    assert mission_code(publisher, publisher) != mission_code(mission, publisher)


def test_invite_never_falls_back_to_an_unrelated_mission(qtbot, tmp_path, monkeypatch):
    window, bridge, dialog = station(qtbot, tmp_path, "away1")
    try:
        keys = [(str(uuid.uuid4()), str(uuid.uuid4())) for _ in range(2)]
        info = dict(published_mission_title="Same title", role="telem", vehicle_mode="balius")
        publications = {key: {"info": info} for key in keys}
        monkeypatch.setattr(bridge, "published_missions", lambda: publications)
        code = mission_code(*keys[0])
        qtbot.keyClicks(dialog.join_code, code[:7].lower())
        assert dialog.join_code.text() == code[:7] and not dialog.join.isEnabled()
        qtbot.keyClicks(dialog.join_code, "!" + code[-1].lower() + "X")
        assert dialog.join_code.text() == code and code in dialog.nearby.currentText()
        assert dialog.join.isEnabled()
        dialog.invite.setText(mission_code(*keys[1]))
        assert not dialog.join_code.text()
        assert tuple(dialog.nearby.currentData()) == keys[1]
        assert dialog.join.isEnabled()
        for value in ("ABC", "00000000", "abc1234!", "rtmission://join/invalid"):
            dialog.invite.setText(value)
            dialog.find_invite()
            assert not dialog.join.isEnabled()
        monkeypatch.setattr("rocket_gnc_monitor.network_ui.mission_code", lambda *_: "ABCD1234")
        dialog.invite.setText("ABCD1234")
        assert not dialog.join.isEnabled()
        assert "Multiple missions" in dialog.message.text()
        dialog.invite.clear()
        assert dialog.nearby.count() == 2
    finally:
        dialog.close()
        window.close()


def test_discover_published_mission_without_an_address(qtbot, tmp_path, monkeypatch):
    from zeroconf import IPVersion, Zeroconf

    # Exercise the actual multicast registration, browser, HTTP identity and join
    # on an isolated loopback interface without advertising to operating stations.
    monkeypatch.setattr("rocket_gnc_monitor.network.runtime.Zeroconf",
                        lambda: Zeroconf(interfaces=["127.0.0.1"], ip_version=IPVersion.V4Only))
    aw, away, ad = station(qtbot, tmp_path / "away", "away2", discovery=True)
    bw, base, bd = station(qtbot, tmp_path / "base", "base", discovery=True)
    try:
        bd.title.setText("Bench rehearsal")
        bd.create.click()
        qtbot.waitUntil(lambda: bd.copy_code.isEnabled() and bd.copy_code.isVisible())
        bd.copy_code.click()
        code = QApplication.clipboard().text()
        assert code == bd.code.text() and re.fullmatch("[A-Z0-9]{8}", code)
        ad.invite.setText(" " + code.lower() + " ")
        ad.lookup.click()
        assert ad.invite.text() == code
        qtbot.waitUntil(lambda: ad.nearby.currentText().startswith("Bench rehearsal"), timeout=20000)
        assert not away.config["peers"]
        ad.join.click()
        qtbot.waitUntil(lambda: any(p["state"] == "ONLINE" for p in base.peers), timeout=15000)
        qtbot.waitUntil(lambda: any(p["state"] == "ONLINE" for p in away.peers), timeout=15000)
        assert away.config["mission_id"] == base.config["mission_id"]
    finally:
        ad.close()
        bd.close()
        aw.close()
        bw.close()
