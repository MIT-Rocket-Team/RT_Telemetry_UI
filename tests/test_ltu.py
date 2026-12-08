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
    address, username, password, label, action = dialog.rows["away2"]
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
