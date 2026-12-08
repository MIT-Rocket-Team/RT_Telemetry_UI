import hashlib
import json
import zipfile

import pytest
from PySide6.QtWidgets import QMainWindow

from rocket_gnc_monitor import update_ui
from rocket_gnc_monitor.updates import (
    APP_NAME,
    MAC,
    RELEASES_URL,
    WINDOWS,
    Update,
    prepare_update,
    select_update,
)


def release(version, platform=WINDOWS):
    tag = "v" + version
    name = f"Telemetry-UI-{tag}-{platform}"
    return dict(tag_name=tag, draft=False, prerelease="-" in tag, assets=[dict(
        name=name, browser_download_url=f"{RELEASES_URL}/download/{tag}/{name}",
        digest="sha256:" + "a" * 64, state="uploaded", size=1024,
    )])


def test_release_order_and_compatibility():
    releases = [release("1.2.0-beta.10"), release("1.2.0-beta.2"), release("1.1.9"),
                release("2.0.0", MAC), release("3.0.0") | {"draft": True}, release("garbage")]
    assert select_update(releases, WINDOWS, "1.2.0-beta.1").tag == "v1.2.0-beta.10"
    assert select_update(releases, MAC, "1.1.0").tag == "v2.0.0"
    assert select_update(releases, WINDOWS, "1.2.0") is None
    releases.append(release("1.2.0"))
    assert select_update(releases, WINDOWS, "1.2.0-rc.1").tag == "v1.2.0"
    assert select_update(releases, WINDOWS, "1.2.0") is None


@pytest.mark.parametrize("key, value", [
    ("browser_download_url", "https://example.org/file"), ("digest", None),
    ("digest", "sha256:abc"), ("size", -1), ("state", "uploading"),
])
def test_reject_untrusted_or_incomplete_release(key, value):
    entry = release("1.3.0")
    entry["assets"][0][key] = value
    assert select_update([entry], WINDOWS, "1.2.0") is None


def make_archive(tmp_path, extra=None):
    path = tmp_path / "package.zip"
    manifest = dict(application=APP_NAME, version="1.3.0", architecture="x64")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{APP_NAME}/{APP_NAME}.exe", b"MZ")
        archive.writestr(f"{APP_NAME}/_internal/vendor/build-manifest.json", json.dumps(manifest))
        if extra:
            archive.writestr(extra, b"x")
    return Update("v1.3.0", path.as_uri(), hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size)


def test_corruption_fails_before_unpacking(tmp_path):
    update = make_archive(tmp_path)
    (tmp_path / "package.zip").write_bytes(b"x" * update.size)
    with pytest.raises(ValueError, match="SHA-256"):
        prepare_update(tmp_path, update, WINDOWS)
    assert not (tmp_path / APP_NAME).exists()


def test_zip_traversal_is_rejected(tmp_path):
    update = make_archive(tmp_path, f"{APP_NAME}/../other")
    with pytest.raises(ValueError, match="contents"):
        prepare_update(tmp_path, update, WINDOWS)
    assert not (tmp_path / "other").exists()


def test_stage_does_not_install_until_operator_restarts(qtbot, tmp_path, monkeypatch):
    window = QMainWindow()
    qtbot.addWidget(window)
    window.help_menu = window.menuBar().addMenu("Help")
    actions = []
    window.quit_application = lambda: actions.append("quit")
    app = tmp_path / "portable"
    app.mkdir()
    monkeypatch.setattr(update_ui, "platform_asset", lambda: WINDOWS)
    monkeypatch.setattr(update_ui, "installed_app", lambda: app)
    monkeypatch.setattr(update_ui, "launch_installer", lambda work, target: actions.append(target))
    dialog = update_ui.UpdateDialog(window)
    dialog.candidate = make_archive(tmp_path)
    dialog.action.click()
    qtbot.waitUntil(lambda: dialog.ready or not dialog.busy)
    assert dialog.ready, dialog.status.text()
    assert not actions
    dialog.action.click()
    assert actions == [app, "quit"]
