import pytest
from PySide6.QtGui import QColor

from rocket_gnc_monitor.away_connections_panel import AwayConnectionsPanel, RadioDialog, health_color
from rocket_gnc_monitor.ltu import RadioPoller, RadioReading, parse_status


@pytest.fixture
def status():
    return {
        "host": {"devmodel": "LTU-XR"},
        "wireless": {
            "mode": "sta-ptp", "rstatus": 5, "count": 1,
            "sta": [{"signal": -67, "rssi": 24, "remote": {"signal": -76}}],
            "polling": {"combined_cap": 120000, "combined_cap_ideal": 240000},
            "stats": {"rx_throughput": 20000000, "tx_throughput": 10000000},
        },
    }


def test_rates_share_one_scale_and_signal_uses_local_dbm(status):
    reading = parse_status(status)
    assert reading == RadioReading(-67, 120, 240, 30)
    assert reading.bar_fractions == (0.5, 0.125)
    status["wireless"]["polling"].pop("combined_cap_ideal")
    assert parse_status(status).bar_fractions == (1, 0.25)
    status["wireless"]["stats"]["rx_throughput"] = 150000000
    assert parse_status(status).bar_fractions == (1, 1)
    status["wireless"]["polling"]["combined_cap"] = 0
    assert parse_status(status).bar_fractions == (0, 0)


def test_stale_peer_fields_do_not_imply_association(status):
    wireless = status["wireless"]
    wireless["rstatus"] = 1
    assert parse_status(status) is None
    wireless["mode"] = "ap-ptp"
    assert parse_status(status).signal_dbm == -67
    wireless["count"] = 0
    assert parse_status(status) is None
    wireless["count"] = 1
    wireless["sta"] = []
    assert parse_status(status) is None


@pytest.mark.parametrize("signal, shade", [
    (-65, "good"), (-66, "fair"), (-75, "fair"), (-76, "bad"),
    (0, "offline"), (None, "offline"), (float("nan"), "offline"),
])
def test_signal_colors(status, signal, shade):
    status["wireless"]["sta"][0]["signal"] = signal
    assert parse_status(status).signal_color == shade


def test_radio_stack_is_independent_of_station_app_and_expires(qtbot, monkeypatch, status):
    panel = AwayConnectionsPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(RadioPoller, "start", lambda self: None)
    dialog = RadioDialog(panel)
    qtbot.addWidget(dialog)
    address, label, action = dialog.rows["away2"]
    username, password = dialog.username, dialog.password
    address.setText("192.0.2.20")
    username.setText("test")
    password.setText("test")
    action.click()
    assert not password.text()
    poller = panel.radios["away2"]
    poller._report("Connected", parse_status(status))
    assert label.text() == "Connected"
    tile = panel.tiles["away2"]
    assert not tile.reading.online
    assert "-67 dBm" in tile.accessibleDescription()
    assert "30 Mbps of 120 Mbps" in tile.toolTip()
    assert panel.tiles["away1"].radio is None
    tile.setFixedSize(200, 266)
    image = tile.grab().toImage()
    scale = image.devicePixelRatio()
    def bar_color(y):
        return image.pixelColor(round(55 * scale), round(y * scale))

    # Chart spans y=44..204. Bottom 20 px used, next 60 spare, top 80 unavailable.
    assert bar_color(195) == QColor(health_color("fair"))
    assert bar_color(160) == QColor(health_color("good"))
    assert bar_color(85) != QColor(health_color("good"))
    panel.observe_link("away2", online=True, ping_ms=5)
    panel.observe_rocket("away2", sample_age_ms=10)
    assert tile.radio.signal_color == "fair"
    poller._expiry.start(1)
    qtbot.waitUntil(lambda: tile.radio is None)
    assert tile.reading.online and tile.reading.rocket_quality == 1
    assert "-67 dBm" not in tile.accessibleDescription()
    action.click()
    assert not panel.radios


def paired_status(status):
    status["interfaces"] = [
        {"ifname": "eth0", "hwaddr": "02:00:00:00:00:01"},
        {"ifname": "ath0", "hwaddr": "02:00:00:00:00:02"},
    ]
    peer = status["wireless"]["sta"][0]
    peer.update(mac="02:00:00:00:00:03", lastip="192.0.2.5")
    peer["remote"].update(ipaddr=["192.0.2.6"], devmodel="LTU-XR")
    return status


def test_pair_identity_only_comes_from_a_current_association(status):
    from rocket_gnc_monitor.ltu import radio_endpoints
    data = paired_status(status)
    address = "192.0.2.4"
    managed, peer = radio_endpoints(data, address, parse_status(data))
    assert (managed.role, managed.mac, managed.address, managed.signal_dbm) == (
        "Station", "02:00:00:00:00:02", address, -67)
    assert (peer.role, peer.mac, peer.address, peer.signal_dbm) == (
        "Access point", "02:00:00:00:00:03", "192.0.2.6", -76)
    data["wireless"]["mode"] = "ap-ptp"
    data["wireless"]["sta"][0]["remote"] = {"ipaddr": [None, "0.0.0.0", "<b>bad</b>"], "signal": True}
    managed, peer = radio_endpoints(data, address, parse_status(data))
    assert managed.role == "Access point" and peer.role == "Station"
    assert peer.address == "192.0.2.5" and peer.signal_dbm is None
    data["wireless"]["count"] = 0
    managed, peer = radio_endpoints(data, address, parse_status(data))
    assert peer is None and managed.signal_dbm is None


@pytest.mark.parametrize("site,role", [
    ("base", "telemetry"), ("away1", "telemetry"), ("base", "video"), ("away3", "video")
])
def test_header_radio_status_works_without_a_mission(qtbot, monkeypatch, tmp_path, status, site, role):
    from rocket_gnc_monitor.ltu import radio_endpoints
    from rocket_gnc_monitor.station_profile import StationProfile
    from rocket_gnc_monitor.station_workspace import StationWindow

    starts = []
    monkeypatch.setattr(RadioPoller, "start", lambda self: starts.append(self.address))
    window = StationWindow(tmp_path, profile=StationProfile(station=site, role=role), auto_place=False)
    qtbot.addWidget(window)
    window.show()
    assert window.workspace_radios.isVisible() and window.station_network is None
    window.workspace_radios.click()
    monitor = window.radio_monitor
    dialog = monitor.dialog
    assert dialog.isVisible() and not dialog.isModal()
    address, state, action = dialog.rows["away1"]
    user, password = dialog.username, dialog.password
    dialog.rows["base"][0].setText("192.0.2.6")
    address.setText("192.0.2.4")
    user.setText("operator")
    password.setText("session")
    action.click()
    assert not password.text()
    radio = monitor.radios["away1"]
    data = paired_status(status)
    reading = parse_status(data)
    ends = radio_endpoints(data, radio.address, reading)
    radio._report("Connected", reading, ends)
    path = dialog.paths["away1"]
    assert state.text() == "Connected" and "2 radios identified" in dialog.summary.text()
    assert "192.0.2.4" in path.managed.text() and "192.0.2.6" in path.peer.text()
    assert "-76 dBm" in path.peer.text() and "120 Mbps" in path.metrics.text()
    assert path.side.currentIndex() == 0
    path.side.setCurrentIndex(2)
    assert "MY END" in path.peer.text() and "MY END" not in path.managed.text()
    dialog.close()
    if window.main_base:
        assert window.away_connections.tiles["away1"].radio == reading
        window.away_connections.radio_button.click()
    else:
        window.workspace_radios.click()
    assert monitor.dialog is dialog and starts == ["192.0.2.4"]
    assert window.station_network is None
    with pytest.raises(ValueError, match="different IPv4"):
        monitor.configure(dict(monitor.addresses, away2="192.0.2.6"), "operator", "session")
    radio._report("Stale")
    assert path.peer.text() == "—" and path.side.currentIndex() == 0
    assert "Mbps" not in path.metrics.text() and "identified" not in dialog.summary.text()
    action.click()
    assert not monitor.radios and not radio._password
    window.close()


def test_saved_login_rejects_changed_radio_before_submitting(qtbot, monkeypatch):
    from unittest.mock import Mock
    radio = RadioPoller("192.0.2.1", "test", "test", fingerprint=b"p" * 32)
    reply = Mock()
    cert = reply.sslConfiguration.return_value.peerCertificate.return_value
    cert.isNull.return_value = False
    cert.digest.return_value = b"q" * 32
    monkeypatch.setattr(radio, "sender", lambda: reply)
    monkeypatch.setattr(radio, "_request", Mock())
    radio._reply = reply
    radio._encrypted()
    reply.abort.assert_called_once()
    radio._finished(reply, "login")
    assert radio.status == "Certificate changed" and not radio._password
    radio._request.assert_not_called()


def test_one_login_per_network_and_legacy_base_pin():
    from rocket_gnc_monitor.ltu_keychain import DEFAULT_ADDRESSES, RadioKeychain, RadioProfile
    profile = RadioProfile("operator", "test value", DEFAULT_ADDRESSES, {"192.168.1.20": b"a" * 32})
    args, stdin = RadioKeychain.command("save", profile)
    assert args == ["-i"] and profile.password not in repr(profile)
    assert RadioProfile.decode(bytes.fromhex(stdin.split()[-1].decode())) == profile
    legacy = b'["192.168.1.20","operator","test value","' + b'61' * 32 + b'"]'
    assert RadioProfile.decode(legacy) == profile
    for invalid in (b"{}", b"[]", profile.encode().replace(b"192.168.1.24", b"192.168.1.21"),
                    profile.encode().replace(b"61" * 32, b"x"), profile.encode().replace(b"192.168.1.21", b"bad")):
        with pytest.raises(ValueError):
            RadioProfile.decode(invalid)


def test_shared_login_controls_and_reconnect(qtbot, monkeypatch):
    from rocket_gnc_monitor.ltu_keychain import SLOTS
    panel = AwayConnectionsPanel()
    qtbot.addWidget(panel)
    monitor = panel.radio_monitor
    saved = {}

    def keychain(operation, callback, profile=None):
        if operation == "forget":
            saved.clear()
        elif operation == "save":
            saved["profile"] = profile
        callback(True, saved.get("profile"))

    monkeypatch.setattr(monitor.keychain, "available", True)
    monkeypatch.setattr(monitor.keychain, "run", keychain)
    monkeypatch.setattr(RadioPoller, "start", lambda self: None)
    monitor.show_dialog()
    dialog = monitor.dialog
    assert list(dialog.rows) == list(SLOTS)
    assert [row[0].text() for row in dialog.rows.values()] == [f"192.168.1.{i}" for i in range(20, 25)]
    dialog.username.setText("operator")
    dialog.password.setText("test value")
    dialog.rows["away4"][0].setText("192.0.2.99")
    dialog.connect_all.click()
    assert not dialog.password.text()
    assert len(monitor.radios) == 5 and monitor.radios["away4"].address == "192.0.2.99"
    assert {r._password for r in monitor.radios.values()} == {"test value"}
    assert not monitor.profile and not dialog.remember.isVisible()
    for key in ("base", "away1"):
        radio = monitor.radios[key]
        radio.trusted = radio._authenticated = True
        radio._fingerprint = key[0].encode() * 32
        radio._report("No peer")
    dialog.remember.click()
    assert len(saved["profile"].pins) == 2
    assert dialog.remember.text() == "Saved"
    dialog.disconnect_all.click()
    assert not monitor.radios and not radio._password
    monitor.clear_session()
    monitor.restore_logins()
    assert set(monitor.radios) == {"base", "away1"}
    assert monitor.radios["base"].verified_pin is None
    assert monitor.radios["base"]._fingerprint == b"b" * 32
    assert monitor.addresses["away4"] == "192.0.2.99"
    dialog.rows["away2"][2].click()
    assert not monitor.radios["away2"].trusted
    monitor.radios["away2"]._report("Login failed")
    assert "away2" not in monitor.radios and "base" in monitor.radios
    dialog.forget.click()
    assert not saved and not monitor.radios and not monitor._password and not monitor.pins
    monitor.shutdown()


def test_untrusted_new_addresses_do_not_receive_shared_password(qtbot, monkeypatch):
    from unittest.mock import Mock
    radio = RadioPoller("192.0.2.10", "operator", "value")
    reply = Mock()
    cert = reply.sslConfiguration.return_value.peerCertificate.return_value
    cert.isNull.return_value = False
    cert.digest.return_value = b"a" * 32
    reply.attribute.return_value = 200
    from PySide6.QtNetwork import QNetworkReply
    reply.error.return_value = QNetworkReply.NetworkError.NoError
    radio._reply = reply
    with pytest.raises(RuntimeError):
        radio._request("submit")
    monkeypatch.setattr(radio, "_request", Mock())
    radio._finished(reply, "login")
    assert radio.pending_pin and not radio.verified_pin and not radio.trusted
    radio._poll()
    radio._request.assert_not_called()
    radio.trust()
    radio._request.assert_called_once_with("submit")
    assert not radio.verified_pin
    radio.stop()


def test_base_association_fallback_and_duplicate_link_count(qtbot, monkeypatch, status):
    from rocket_gnc_monitor.ltu import associations
    panel = AwayConnectionsPanel()
    qtbot.addWidget(panel)
    m = panel.radio_monitor
    monkeypatch.setattr(RadioPoller, "start", lambda self: None)
    m.configure(m.addresses, "operator", "test")
    m.show_dialog()
    m.connect_radio("base")
    base = m.radios["base"]
    data = paired_status(status)
    data["wireless"]["sta"][0]["remote"]["ipaddr"] = [m.addresses["away1"]]
    managed, links = associations(data, base.address)
    peer, reading = links[0]
    base._report("Connected", reading, (managed, peer), links=links)
    assert panel.tiles["away1"].radio == reading
    assert not panel.tiles["away2"].radio
    m.connect_radio("away1")
    direct = m.radios["away1"]
    direct._report("Connected", RadioReading(-76, 120, 240, 30), (peer, managed))
    assert "1 / 4 links up" in m.dialog.summary.text()
    assert "2 radios identified" in m.dialog.summary.text()
    assert panel.tiles["away1"].radio.signal_dbm == -76
    direct._report("Stale")
    assert panel.tiles["away1"].radio.signal_dbm == -67
    base._report("Stale")
    assert panel.tiles["away1"].radio is None
    direct._report("Connected", reading, (managed, peer))
    assert m.link("away1") == ("Unexpected peer", None)
    m.shutdown()


def test_base_multiple_peers_no_aggregate_rates_or_invented_slots(qtbot, monkeypatch, status):
    from rocket_gnc_monitor.ltu import associations
    panel = AwayConnectionsPanel()
    qtbot.addWidget(panel)
    m = panel.radio_monitor
    monkeypatch.setattr(RadioPoller, "start", lambda self: None)
    m.configure(m.addresses, "operator", "test")
    m.connect_radio("base")
    base = m.radios["base"]
    status["wireless"].update(mode="ap", count=3, sta=[
        {"signal": -64, "lastip": m.addresses["away3"]},
        {"signal": -77, "lastip": m.addresses["away1"]},
        {"signal": -56, "lastip": "192.0.2.200"}])
    managed, links = associations(status, base.address)
    base._report("Connected", endpoints=(managed, None), links=links)
    assert panel.tiles["away3"].radio == RadioReading(-64, None, None, None)
    assert panel.tiles["away1"].radio.signal_dbm == -77
    assert panel.tiles["away2"].radio is None
    assert list(m.radios) == ["base"]
    base._report("Connected", endpoints=(managed, None), links=links + links)
    assert not panel.tiles["away1"].radio
    base._expiry.start(1)
    qtbot.waitUntil(lambda: not base.links)
    m.shutdown()


def test_windows_credential_roundtrip():
    import sys
    import uuid
    if sys.platform != "win32":
        pytest.skip("Windows Credential Manager")
    from rocket_gnc_monitor.ltu_keychain import _windows_credential
    target = "test.telemetry.ltu." + uuid.uuid4().hex
    try:
        assert _windows_credential("load", target=target) is None
        _windows_credential("save", b"synthetic test", target=target)
        assert _windows_credential("load", target=target) == b"synthetic test"
    finally:
        _windows_credential("forget", target=target)
    assert _windows_credential("load", target=target) is None


def test_macos_credential_roundtrip(qtbot, monkeypatch):
    import sys
    import uuid
    if sys.platform != "darwin":
        pytest.skip("macOS Keychain")
    from rocket_gnc_monitor import ltu_keychain as store
    monkeypatch.setattr(store, "_MAC_ID", ["-s", "test.telemetry.ltu." + uuid.uuid4().hex, "-a", "test"])
    chain = store.RadioKeychain(None)
    profile = store.RadioProfile("operator", "test ! ä", store.DEFAULT_ADDRESSES,
                                 {ip: bytes([i]) * 32 for i, ip in enumerate(store.DEFAULT_ADDRESSES.values())})

    def call(operation, value=None):
        replies = []
        chain.run(operation, lambda ok, result: replies.append((ok, result)), value)
        qtbot.waitUntil(lambda: bool(replies), timeout=16000)
        return replies[0]

    try:
        assert call("save", profile) == (True, None)
        assert call("load") == (True, profile)
    finally:
        assert call("forget") == (True, None)
    assert call("load") == (True, None)
