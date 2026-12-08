"""Build a two-step Finder installer for a signed native Telemetry UI bundle."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import dmgbuild
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
APP = "RT_Telemetry_UI.app"
HELPER = "Allow App.command"
SIZE = (700, 460)


def write_helper(app, output):
    manifest = json.loads((app / "Contents/Resources/vendor/build-manifest.json").read_text())
    version = manifest["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+)?", version):
        raise ValueError("Invalid bundle version")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    details = subprocess.run(
        ["/usr/bin/codesign", "-d", "--verbose=3", app], capture_output=True, text=True, check=True
    ).stderr
    match = re.search(r"^CDHash=([0-9a-f]{40})$", details, re.MULTILINE)
    if not match or "Identifier=edu.mit.rocketteam.gncmonitor.v0a" not in details.splitlines():
        raise ValueError("Unexpected app signature")
    template = (PACKAGING / "allow-RT_Telemetry_UI.sh").read_text()
    output.write_text(template.replace("@CDHASH@", match[1]).replace("@VERSION@", version))
    output.chmod(0o755)


def render_background(folder):
    # dmgbuild combines the two PNGs into a multi-resolution Finder TIFF.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _application = QGuiApplication.instance() or QGuiApplication([])
    renderer = QSvgRenderer(str(PACKAGING / "installer.svg"))
    if not renderer.isValid() or renderer.defaultSize().toTuple() != SIZE:
        raise ValueError("Installer artwork does not match the Finder window")
    for scale, name in ((1, "background.png"), (2, "background@2x.png")):
        image = QImage(SIZE[0] * scale, SIZE[1] * scale, QImage.Format.Format_RGB32)
        with QPainter(image) as painter:
            renderer.render(painter)
        if not image.save(str(folder / name)):
            raise OSError(f"Could not write {name}")
    return folder / "background.png"


def set_helper_icon(helper):
    # Finder's generic shell-script thumbnail looks like a text document.
    icon = helper.with_suffix(".png")
    renderer = QSvgRenderer(str(PACKAGING / "installer-command.svg"))
    image = QImage(512, 512, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    with QPainter(image) as painter:
        renderer.render(painter)
    if not renderer.isValid() or not image.save(str(icon)):
        raise OSError("Could not draw the Terminal script icon")
    script = """function run(paths) {
        ObjC.import("AppKit")
        const image = $.NSImage.alloc.initWithContentsOfFile(paths[0])
        if (!$.NSWorkspace.sharedWorkspace.setIconForFileOptions(image, paths[1], 0))
            throw new Error("Could not set the Terminal script icon")
    }"""
    subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script, icon, helper], check=True)


def package(app, output):
    if app.name != APP or not app.is_dir():
        raise ValueError(f"Expected {APP}")
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        folder = Path(temporary)
        helper = folder / HELPER
        write_helper(app, helper)
        set_helper_icon(helper)
        image = folder / output.name
        dmgbuild.build_dmg(
            str(image),
            "RT_Telemetry_UI",
            settings={
                "format": "UDZO",
                "files": [str(app), str(helper)],
                "symlinks": {"Applications": "/Applications"},
                "background": str(render_background(folder)),
                # Allow room for Finder's title, path and status bars.
                "window_rect": ((160, 120), (SIZE[0], SIZE[1] + 86)),
                "icon_size": 84,
                "text_size": 13,
                "icon_locations": {APP: (176, 195), "Applications": (524, 195), HELPER: (524, 363)},
            },
        )
        subprocess.run(["/usr/bin/hdiutil", "verify", image], check=True)
        image.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package(args.app.resolve(), args.output.resolve())
