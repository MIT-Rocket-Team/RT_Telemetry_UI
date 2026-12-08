"""Select GitHub releases and prepare verified desktop packages beside the installed app."""

import hashlib
import json
import os
import platform
import plistlib
import re
import subprocess
import sys
import sysconfig
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import __version__

REPOSITORY = "MIT-Rocket-Team/RT_Telemetry_UI"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=100"
APP_NAME = "RT_Telemetry_UI"
WINDOWS = "Windows-x64.zip"
MAC = "macOS-arm64.dmg"


@dataclass(frozen=True)
class Update:
    tag: str
    url: str
    sha256: str
    size: int


def platform_asset():
    if sys.platform == "win32" and sysconfig.get_platform() == "win-amd64":
        return WINDOWS
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return MAC
    return None


def version_key(version):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?", version, re.ASCII)
    if not match:
        return None
    major, minor, patch, stage, number = match.groups()
    order = {"alpha": 0, "beta": 1, "rc": 2, None: 3}
    return int(major), int(minor), int(patch), order[stage], int(number or 0)


def select_update(releases, platform_name, current=__version__):
    """Compare versions, including prereleases, independent of publication order."""
    if not isinstance(releases, list):
        raise ValueError("Unexpected GitHub release list")
    best = version_key(current)
    selected = None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is not False:
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v") or len(tag) > 64:
            continue
        version = version_key(tag[1:])
        if not version or version <= best:
            continue
        name = f"Telemetry-UI-{tag}-{platform_name}"
        url = f"{RELEASES_URL}/download/{tag}/{name}"
        assets = release.get("assets")
        if not isinstance(assets, list):
            continue
        for asset in assets:
            if not isinstance(asset, dict) or asset.get("name") != name or asset.get("browser_download_url") != url:
                continue
            digest, size = asset.get("digest"), asset.get("size")
            if (asset.get("state") != "uploaded" or type(size) is not int or not 0 < size <= 1024**3
                    or not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-f]{64}", digest)):
                continue
            selected = Update(tag, url, digest[7:], size)
            best = version
            break
    return selected


def installed_app():
    executable = Path(sys.executable).resolve()
    if not getattr(sys, "frozen", False) or executable.stem != APP_NAME:
        raise ValueError("Updates require a packaged Telemetry UI installation.")
    if platform_asset() == WINDOWS and (executable.parent / "_internal").is_dir():
        return executable.parent
    if platform_asset() == MAC and executable.parents[2].suffix == ".app":
        if executable.parents[3].name == "Helpers":
            raise ValueError("Use GitHub releases to update this universal macOS installation.")
        return executable.parents[2]
    raise ValueError("Unsupported Telemetry UI installation.")


def extract_windows(archive, work):
    with zipfile.ZipFile(archive) as package:
        total = 0
        for item in package.infolist():
            parts = item.filename.rstrip("/").split("/")
            total += item.file_size
            if (parts[0] != APP_NAME or any(part in ("", ".", "..") for part in parts)
                    or "\\" in item.filename or ":" in item.filename or total > 2 * 1024**3):
                raise ValueError("Unexpected Windows update contents")
        package.extractall(work)
    folder = work / APP_NAME
    if not (folder / f"{APP_NAME}.exe").is_file():
        raise ValueError("Missing Windows application")
    return folder / "_internal"


def extract_mac(archive, work):
    mount = work / "image"
    mount.mkdir()
    bundle = work / f"{APP_NAME}.app"
    subprocess.run(["/usr/bin/hdiutil", "attach", archive, "-readonly", "-nobrowse", "-noautoopen",
                    "-mountpoint", mount], check=True, capture_output=True, timeout=120)
    try:
        subprocess.run(["/usr/bin/ditto", mount / bundle.name, bundle], check=True, timeout=120)
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", mount], check=True, capture_output=True, timeout=60)
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", bundle], check=True, timeout=90)
    with (bundle / "Contents/Info.plist").open("rb") as handle:
        info = plistlib.load(handle)
    if (info.get("CFBundleIdentifier") != "edu.mit.rocketteam.gncmonitor.v0a"
            or info.get("CFBundleExecutable") != APP_NAME):
        raise ValueError("Unexpected macOS application")
    return bundle / "Contents/Resources"


def prepare_update(work, update, platform_name):
    archive = work / Path(update.url).name
    with archive.open("rb") as handle:
        if archive.stat().st_size != update.size or hashlib.file_digest(handle, "sha256").hexdigest() != update.sha256:
            raise ValueError("The update failed SHA-256 verification. Download it again.")
    if platform_name == WINDOWS:
        resources = extract_windows(archive, work)
        architecture = "x64"
    elif platform_name == MAC:
        resources = extract_mac(archive, work)
        architecture = "aarch64"
    else:
        raise ValueError("Unsupported platform")
    manifest = json.loads((resources / "vendor/build-manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("application") != APP_NAME or manifest.get("version") != update.tag[1:]
            or manifest.get("architecture") != architecture):
        raise ValueError("The downloaded application does not match the requested release.")
    archive.unlink()


def launch_installer(work, target):
    """Run a separate helper that waits for normal shutdown before replacing files."""
    scripts = Path(sys._MEIPASS) / "resources" / "updates"
    env = {**os.environ, "RT_UPDATE_PID": str(os.getpid()), "RT_UPDATE_DIR": str(work),
           "RT_UPDATE_TARGET": str(target), "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    if sys.platform == "win32":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [shell, "-NoProfile", "-NonInteractive", "-Command",
                   (scripts / "install.ps1").read_text(encoding="utf-8")]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        command = ["/bin/sh", "-c", (scripts / "install.sh").read_text(encoding="utf-8")]
        flags = 0
    subprocess.Popen(command, env=env, cwd=target.parent, creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
