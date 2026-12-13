"""Team launch-pad and station positions; MGRS presets contain no elevation."""

from types import MappingProxyType

from .domain import Mission
from .location import decode_mgrs


URRG_LAUNCH_MGRS = "18TUN2061530290"
URRG_STATION_MGRS = MappingProxyType({
    "base": "18TUN2063730181",
    "away1": "18TUN2177730106",
    "away2": "18TUN2291333237",
    "away3": "18TUN2015031101",
    "away4": "18TUN2259229678",
})

# Pad from the supplied Iris iteration 6 ORK. The separate launch marker and
# GS pins are 100 m grid estimates registered from Iris CDR slide 380 against
# the project's FAR orthoimage. Replace these when the original pins arrive.
FAR_LAUNCH_MGRS = "11SMV2638011886"
FAR_STATION_MGRS = MappingProxyType({
    "base": "11SMV265118",
    "away1": "11SMV260217",
    "away2": "11SMV382111",
    "away3": "11SMV312066",
    "away4": "11SMV206170",
})
LAUNCH_MGRS = MappingProxyType({"URRG": URRG_LAUNCH_MGRS, "FAR": FAR_LAUNCH_MGRS})
STATION_MGRS = MappingProxyType({"URRG": URRG_STATION_MGRS, "FAR": FAR_STATION_MGRS})


def mission_for_station(profile):
    """Create a new startup mission; opening a saved mission remains authoritative."""
    mission = Mission(name=f"{profile.vehicle_label} Launch")
    site = profile.launch_site.upper()
    if site in LAUNCH_MGRS:
        launch = decode_mgrs(LAUNCH_MGRS[site])
        mission.latitude, mission.longitude = launch.latitude, launch.longitude
        mission.launch_location_format = "mgrs"
        mission.launch_location_code = launch.code
        mission.launch_site_name = site
        mission.site_configured = True
        if profile.station != "base":
            station = decode_mgrs(STATION_MGRS[site][profile.station])
            mission.pointer_latitude, mission.pointer_longitude = station.latitude, station.longitude
            mission.pointer_location_format = "mgrs"
            mission.pointer_location_code = station.code
            mission.pointer_site_name = f"{site}:{profile.station}"
            mission.pointer_site_configured = True
    return mission.validate()
