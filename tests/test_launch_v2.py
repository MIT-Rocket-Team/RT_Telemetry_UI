"""Single-display launch workspaces retain the same controller and hardware."""

import gc

import pytest
from PySide6.QtCore import QCoreApplication, QEvent

from rocket_gnc_monitor.station_profile import StationProfile
from rocket_gnc_monitor.station_workspace import StationWindow


@pytest.mark.parametrize("vehicle", ["balius", "iris"])
def test_old_launch_profile_opens_standard_base(qtbot, tmp_path, vehicle):
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    profile = StationProfile(vehicle=vehicle, display_mode="launch_v2", launch_site="urrg")
    w = StationWindow(tmp_path, profile=profile, auto_place=False)
    qtbot.addWidget(w)
    try:
        w.show()
        w.resize(1280, 800)
        qtbot.wait(100)
        c = w.controller
        assert c.board_layout == "launch" and c.workers == {"telemetry": None}
        assert w.wifi_panel is None and not c.pointer_connected and not c.can_command
        assert w.station_mode == "base" and w.workspace_title.text() == "BASE STATION"
        assert c.mission.name == f"{vehicle.title()} Launch" and c.mission.launch_site_name == "URRG"
        assert not w.companion.isVisible() and not w.cards["antenna"].isVisible()
        assert w.main_base and w.base_tabs is None
        assert w.pointer_preview.isVisible()
        assert w.telemetry_source.isVisible()
        w.arrange_displays()
        assert not w.companion.isVisible()
    finally:
        w.close()
