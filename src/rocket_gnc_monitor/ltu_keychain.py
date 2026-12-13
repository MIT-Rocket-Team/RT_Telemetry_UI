"""One per-user LTU network profile, with a separate certificate pin for each address."""

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from ipaddress import IPv4Address

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from .away_connection_health import AWAY_STATIONS

SLOTS = ("base", *AWAY_STATIONS)
DEFAULT_ADDRESSES = {key: f"192.168.1.{20 + i}" for i, key in enumerate(SLOTS)}
# Retain the beta Mac service name so the existing .20 login can be upgraded in place.
_MAC_ID = ["-s", "edu.mit.rocketteam.telemetry.ltu.away1", "-a", "away1"]
_WIN_TARGET = "edu.mit.rocketteam.telemetry.ltu"


def radio_address(text):
    try:
        ip = IPv4Address(text)
        if isinstance(text, str) and not (ip.is_multicast or ip.is_unspecified or ip.is_loopback
                                          or int(ip) == 0xffffffff):
            return str(ip)
    except ValueError:
        pass
    raise ValueError("Enter a unicast IPv4 address")


@dataclass(frozen=True)
class RadioProfile:
    username: str
    password: str = field(repr=False)
    addresses: dict[str, str]
    pins: dict[str, bytes]

    def encode(self):
        return json.dumps({"username": self.username, "password": self.password,
                           "addresses": self.addresses,
                           "pins": {ip: pin.hex() for ip, pin in self.pins.items()}},
                          separators=(",", ":")).encode()

    @classmethod
    def decode(cls, raw):
        record = json.loads(raw)
        if isinstance(record, list) and len(record) == 4:
            address, user, password, pin = record
            addresses = DEFAULT_ADDRESSES.copy()
            if address != addresses["base"]:
                addresses["away1"] = radio_address(address)
            record = dict(username=user, password=password, addresses=addresses, pins={address: pin})
        if not isinstance(record, dict):
            raise ValueError("Invalid network profile")
        user, password = record.get("username"), record.get("password")
        addresses, pins = record.get("addresses"), record.get("pins")
        if (not isinstance(user, str) or not user or not isinstance(password, str) or not password
                or not isinstance(addresses, dict) or set(addresses) != set(SLOTS)
                or len({radio_address(ip) for ip in addresses.values()}) != len(SLOTS)
                or not isinstance(pins, dict) or not pins or not set(pins).issubset(addresses.values())
                or not all(isinstance(pin, str) and re.fullmatch("[0-9a-f]{64}", pin)
                           for pin in pins.values())):
            raise ValueError("Invalid network profile")
        return cls(user, password, addresses, {ip: bytes.fromhex(pin) for ip, pin in pins.items()})


def _windows_credential(operation, data=b"", *, target=_WIN_TARGET):
    """Current user's generic credential. The blob never enters a command line or file."""
    import ctypes as c
    from ctypes import wintypes as w

    class Credential(c.Structure):
        _fields_ = [
            ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR), ("Comment", w.LPWSTR),
            ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.c_void_p),
            ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", c.c_void_p),
            ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
        ]

    api = c.WinDLL("advapi32", use_last_error=True)
    generic, local_machine, missing = 1, 2, 1168
    if operation == "load":
        item = c.POINTER(Credential)()
        if api.CredReadW(target, generic, 0, c.byref(item)):
            try:
                return c.string_at(item.contents.CredentialBlob, item.contents.CredentialBlobSize)
            finally:
                api.CredFree(item)
    elif operation == "save":
        blob = c.create_string_buffer(data)
        item = Credential(Type=generic, TargetName=target, UserName="LTU-XR", Persist=local_machine,
                          CredentialBlob=c.addressof(blob), CredentialBlobSize=len(data))
        if api.CredWriteW(c.byref(item), 0):
            return None
    elif operation == "forget":
        if api.CredDeleteW(target, generic, 0):
            return None
    else:
        raise ValueError("Unknown credential operation")
    error = c.get_last_error()
    if error == missing and operation != "save":
        return None
    raise c.WinError(error)


class RadioKeychain(QObject):
    """Serialize credential operations off the GUI thread. Never log process I/O."""

    available = sys.platform in ("darwin", "win32")
    finished = Signal(bool, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.pending = None
        self.finished.connect(self._done)

    @staticmethod
    def command(operation, profile=None):
        if operation == "load":
            return ["find-generic-password", *_MAC_ID, "-w"], b""
        if operation == "forget":
            return ["delete-generic-password", *_MAC_ID], b""
        if operation == "save":
            data = profile.encode().hex()
            return ["-i"], f"add-generic-password {' '.join(_MAC_ID)} -U -X {data}\n".encode()
        raise ValueError("Unknown Keychain operation")

    @Slot(bool, object)
    def _done(self, ok, raw):
        callback, self.pending = self.pending, None
        if callback is None:
            return
        value = None
        if ok and raw is not None:
            try:
                value = RadioProfile.decode(raw)
            except (ValueError, TypeError, RecursionError):
                ok = False
        callback(ok, value)

    def run(self, operation, callback, profile=None):
        if self.pending or not self.available:
            return
        self.pending = callback
        def work():
            try:
                if sys.platform == "win32":
                    result = _windows_credential(operation, profile.encode() if profile else b"")
                    ok = True
                else:
                    args, data = self.command(operation, profile)
                    completed = subprocess.run(["/usr/bin/security", *args], input=data,
                                               capture_output=True, timeout=15)
                    # A missing item returns 44. Interactive saves can fail only on stderr.
                    ok = (completed.returncode == 0 and (operation != "save" or not completed.stderr)
                          or completed.returncode == 44 and operation != "save")
                    result = completed.stdout if completed.returncode == 0 and operation == "load" else None
            except (OSError, ValueError, subprocess.TimeoutExpired):
                ok, result = False, None
            try:
                self.finished.emit(ok, result)
            except RuntimeError:
                pass  # The workspace closed during a native credential operation.

        QThreadPool.globalInstance().start(work)

    def stop(self):
        self.pending = None
