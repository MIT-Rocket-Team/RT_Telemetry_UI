"""Read-only LTU-XR point-to-point radio monitoring for the Base dashboard."""

import json
import secrets
from dataclasses import dataclass
from ipaddress import AddressValueError, IPv4Address

from PySide6.QtCore import QCryptographicHash, QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import (
    QHttpMultiPart,
    QHttpPart,
    QNetworkAccessManager,
    QNetworkProxy,
    QNetworkReply,
    QNetworkRequest,
    QSslError,
)


@dataclass(frozen=True)
class RadioReading:
    signal_dbm: float | None
    capacity_mbps: float | None
    ideal_mbps: float | None
    used_mbps: float | None

    @property
    def signal_color(self):
        if self.signal_dbm is None:
            return "offline"
        if self.signal_dbm >= -65:
            return "good"
        return "fair" if self.signal_dbm >= -75 else "bad"

    @property
    def bar_fractions(self):
        if not self.capacity_mbps:
            return 0.0, 0.0
        scale = max(self.ideal_mbps or 0, self.capacity_mbps)
        return self.capacity_mbps / scale, min(self.used_mbps or 0, self.capacity_mbps) / scale


def _rate(value):
    # Reject JSON flags, negative sentinels and non-finite/overflowing measurements.
    return type(value) in (int, float) and 0 <= value < 1e12


def parse_status(data):
    """Return None for an unassociated radio. Reject unrelated management replies."""
    if not isinstance(data, dict) or not isinstance(data.get("host"), dict):
        raise TypeError("Invalid status")
    wireless = data.get("wireless")
    if data["host"].get("devmodel") != "LTU-XR" or not isinstance(wireless, dict):
        raise ValueError("Expected LTU-XR status")
    peers = wireless.get("sta")
    if (wireless.get("count") != 1 or not isinstance(peers, list) or len(peers) != 1
            or not isinstance(peers[0], dict)):
        return None
    # Station firmware reports RUN as 5. AP association is indicated by the peer count.
    if wireless.get("mode") == "sta-ptp" and wireless.get("rstatus") != 5:
        return None
    # The positive "rssi" field is relative to the noise floor. "signal" is in dBm.
    signal = peers[0].get("signal")
    if type(signal) not in (int, float) or not -150 <= signal < 0:
        signal = None
    polling, stats = wireless.get("polling"), wireless.get("stats")
    if not isinstance(polling, dict) or not isinstance(stats, dict):
        raise TypeError("Missing LTU-XR statistics")
    capacity = polling.get("combined_cap")
    ideal = polling.get("combined_cap_ideal")
    rx, tx = stats.get("rx_throughput"), stats.get("tx_throughput")
    # Combined rates count both directions once. Capacity is kbit/s, traffic is bit/s.
    return RadioReading(
        signal,
        capacity / 1000 if _rate(capacity) else None,
        ideal / 1000 if _rate(ideal) and ideal > 0 else None,
        (rx + tx) / 1_000_000 if _rate(rx) and _rate(tx) else None,
    )


class RadioPoller(QObject):
    """One asynchronous HTTPS session per radio, independent of mission heartbeats."""

    changed = Signal()

    def __init__(self, address, username, password, parent=None):
        super().__init__(parent)
        try:
            self.address = str(IPv4Address(address))
        except AddressValueError:
            raise ValueError("Enter an IPv4 address") from None
        self.username = username
        self._password = password
        self.reading = None
        self.status = "Connecting…"
        self._fingerprint = None
        self._reply = None
        self._authenticated = False
        self._manager = QNetworkAccessManager(self)
        self._manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self._poll)
        self._expiry = QTimer(self, singleShot=True, interval=6000)
        self._expiry.timeout.connect(lambda: self._report("Stale"))

    def start(self):
        self._timer.start()
        self._poll()

    def stop(self):
        self._timer.stop()
        self._expiry.stop()
        self._password = ""
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
        self._manager.clearConnectionCache()

    def _report(self, status, reading=None):
        self.status, self.reading = status, reading
        if reading is None:
            self._expiry.stop()
        else:
            self._expiry.start()
        self.changed.emit()

    def _poll(self):
        if self._reply is None:
            self._request("status" if self._authenticated else "login")

    def _request(self, step):
        path = "status.cgi" if step == "status" else "login.cgi"
        request = QNetworkRequest(QUrl(f"https://{self.address}/{path}"))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        if step == "submit":
            form = QHttpMultiPart(QHttpMultiPart.ContentType.FormDataType)
            # LTU v1.5.7's CGI parser expects an unquoted multipart boundary.
            boundary = secrets.token_hex(16).encode()
            form.setBoundary(boundary)
            request.setRawHeader(b"Content-Type", b"multipart/form-data; boundary=" + boundary)
            for name, value in (("username", self.username), ("password", self._password)):
                part = QHttpPart()
                part.setRawHeader(b"Content-Disposition", f'form-data; name="{name}"'.encode())
                part.setBody(value.encode())
                form.append(part)
            reply = self._manager.post(request, form)
            form.setParent(reply)
        else:
            reply = self._manager.get(request)
        self._reply = reply
        reply.setReadBufferSize(256 * 1024)
        reply.sslErrors.connect(self._check_certificate)
        reply.finished.connect(lambda: self._finished(reply, step))
        QTimer.singleShot(5000, reply, reply.abort)

    def _check_certificate(self, errors):
        # These radios ship with self-signed certificates. Trust the first login
        # certificate for this connection only, and reject changes on reconnect.
        allowed = {QSslError.SelfSignedCertificate, QSslError.HostNameMismatch,
                   QSslError.CertificateUntrusted, QSslError.SelfSignedCertificateInChain}
        reply = self.sender()
        cert = reply.sslConfiguration().peerCertificate()
        if cert.isNull() or any(error.error() not in allowed for error in errors):
            return
        fingerprint = cert.digest(QCryptographicHash.Algorithm.Sha256)
        if self._fingerprint is None:
            self._fingerprint = fingerprint
        if self._fingerprint == fingerprint:
            reply.ignoreSslErrors(errors)

    def _finished(self, reply, step):
        reply.deleteLater()
        if reply is not self._reply:
            return
        self._reply = None
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        denied = code in (401, 403, 301, 302, 303, 307, 308)
        if step == "status" and code == 200 and b"text/html" in bytes(reply.rawHeader("Content-Type")):
            denied = True
        if denied and step == "status" and self._authenticated:
            self._authenticated = False
            self._request("login")
        elif step == "submit" and code in (200, 302, 303):
            self._request("status")
        elif denied:
            self.stop()
            self._report("Login failed")
        elif reply.error() == QNetworkReply.NetworkError.SslHandshakeFailedError:
            self.stop()
            self._report("TLS error")
        elif code != 200 or reply.error() != QNetworkReply.NetworkError.NoError:
            self._report("Unreachable")
        elif step == "login":
            self._request("submit")
        else:
            try:
                reading = parse_status(json.loads(bytes(reply.readAll())))
            except (TypeError, ValueError, RecursionError):
                self._report("Invalid status")
                return
            self._authenticated = True
            self._report("Connected" if reading else "No peer", reading)
