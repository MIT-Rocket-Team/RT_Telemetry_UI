"""Background release checks with an explicit download and restart."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTemporaryDir, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from . import __version__
from .updates import (
    API_URL,
    MAC,
    RELEASES_URL,
    installed_app,
    launch_installer,
    platform_asset,
    prepare_update,
    select_update,
)


class UpdateDialog(QDialog):
    prepared = Signal(str)

    def __init__(self, window):
        super().__init__(window)
        self.owner = window
        self.setWindowTitle("Telemetry UI updates")
        self.setMinimumWidth(420)
        self.network = QNetworkAccessManager(self)
        self.reply = self.output = self.work = self.candidate = None
        self.busy = False
        self.ready = False
        self.prepared.connect(self._prepared)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Installed version {__version__}"))
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        row = QHBoxLayout()
        self.release = QPushButton("GitHub releases")
        self.release.clicked.connect(self.open_release)
        row.addWidget(self.release)
        row.addStretch()
        self.action = QPushButton("Check now")
        self.action.clicked.connect(self.proceed)
        row.addWidget(self.action)
        later = QPushButton("Close")
        later.clicked.connect(self.hide)
        row.addWidget(later)
        layout.addLayout(row)
        self.notice = QPushButton(window)
        self.notice.clicked.connect(self.show_updates)
        window.statusBar().addPermanentWidget(self.notice)
        self.notice.hide()
        window.help_menu.addSeparator()
        window.help_menu.addAction("Check for Updates…", self.show_updates)
        self.periodic = QTimer(self, interval=6 * 60 * 60 * 1000)
        self.periodic.timeout.connect(self.check)

    def start(self):
        self.periodic.start()
        QTimer.singleShot(3000, self, self.check)

    def open_release(self):
        url = f"{RELEASES_URL}/tag/{self.candidate.tag}" if self.candidate else RELEASES_URL
        QDesktopServices.openUrl(QUrl(url))

    def show_updates(self):
        self.show()
        self.raise_()
        self.activateWindow()
        if not self.candidate:
            self.check()

    def proceed(self):
        if self.ready:
            try:
                launch_installer(Path(self.work.path()), installed_app())
            except (OSError, ValueError) as exc:
                self.status.setText(f"Could not start the installer. {exc}")
                return
            self.work.setAutoRemove(False)
            self.owner.quit_application()
        elif self.candidate:
            self.download()
        else:
            self.check()

    def check(self):
        if self.busy or self.ready:
            return
        self.status.setText("Checking GitHub releases and prereleases…")
        self._request(API_URL)

    def download(self):
        try:
            target = installed_app()
            folder = target.parent if platform_asset() == MAC else target
            self.work = QTemporaryDir(str(folder / ".rt-update-XXXXXX"))
            if not self.work.isValid():
                raise OSError("Install the app in a writable folder or use GitHub releases.")
            path = Path(self.work.path()) / Path(self.candidate.url).name
            self.output = path.open("xb")
        except (OSError, ValueError) as exc:
            self._error(str(exc))
            return
        self.status.setText(f"Downloading {self.candidate.tag}…")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()
        self._request(self.candidate.url)

    def _request(self, url):
        self.busy = True
        self.action.setEnabled(False)
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", f"RT-Telemetry-UI/{__version__}".encode())
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setTransferTimeout(30000)
        self.reply = self.network.get(request)
        if self.output:
            self.reply.setReadBufferSize(1024 * 1024)
            self.reply.readyRead.connect(self._write_chunk)
        else:
            self.reply.readyRead.connect(self._limit_metadata)
        self.reply.finished.connect(self._finished)

    def _limit_metadata(self):
        if self.reply.bytesAvailable() > 8 * 1024 * 1024:
            self.reply.abort()

    def _write_chunk(self):
        chunk = bytes(self.reply.readAll())
        try:
            if self.output.tell() + len(chunk) > self.candidate.size:
                raise OSError("Unexpected update size")
            self.output.write(chunk)
            self.progress.setValue(self.output.tell() * 100 // self.candidate.size)
        except OSError as exc:
            self._error(f"Download failed. {exc}")

    def _finished(self):
        reply = self.reply
        reply.deleteLater()
        self.reply = None
        if reply.error() != QNetworkReply.NetworkError.NoError or reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200:
            self._error(f"Could not reach GitHub. {reply.errorString()}")
            return
        if self.output:
            try:
                self.output.close()
            except OSError as exc:
                self._error(f"Download failed. {exc}")
                return
            self.output = None
            self.status.setText("Verifying and preparing the update…")
            self.progress.setRange(0, 0)
            QThreadPool.globalInstance().start(self._prepare)
            return
        try:
            self.candidate = select_update(json.loads(bytes(reply.readAll())), platform_asset())
        except (ValueError, TypeError, RecursionError):
            self._error("Could not read the list of releases.")
            return
        self.busy = False
        self.action.setEnabled(True)
        self.notice.setVisible(bool(self.candidate))
        if self.candidate:
            self.notice.setText(f"Update available · {self.candidate.tag}")
            self.status.setText(f"{self.candidate.tag} is available for this computer.")
            self.action.setText(f"Download ({self.candidate.size / 1_000_000:.0f} MB)")
        else:
            self.action.setText("Check again")
            self.status.setText("You have the latest compatible version, including prereleases.")

    def _prepare(self):
        try:
            prepare_update(Path(self.work.path()), self.candidate, platform_asset())
        except Exception as exc:
            self.prepared.emit(f"Could not prepare the update. {exc}")
        else:
            self.prepared.emit("")

    def _prepared(self, error):
        if error:
            self._error(error)
            return
        self.busy = False
        self.ready = True
        self.progress.hide()
        self.status.setText(f"{self.candidate.tag} is verified. Restarting closes the current station session.")
        self.notice.setText("Update ready")
        self.action.setText("Install and restart")
        self.action.setEnabled(True)

    def _error(self, message):
        if self.reply:
            self.reply.finished.disconnect(self._finished)
            self.reply.abort()
            self.reply.deleteLater()
            self.reply = None
        if self.output:
            try:
                self.output.close()
            except OSError:
                pass
            self.output = None
        self.work = None
        self.busy = False
        self.progress.hide()
        self.status.setText(message)
        self.action.setText("Retry download" if self.candidate else "Check again")
        self.action.setEnabled(True)
