"""Malware scanning of uploads (plaintext, before encryption).

* ``StubScanner`` (local/CI): flags the EICAR test signature, nothing else.
* ``ClamAVScanner``: clamd INSTREAM protocol over TCP (optional compose profile).
* Azure: Defender for Storage scans a short-lived quarantine container on upload and writes the
  verdict as a blob index tag; the adapter arrives with the deployment (M9, ADR-0019).
"""

from __future__ import annotations

import socket
import struct
from enum import StrEnum
from typing import Protocol

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class ScanVerdict(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"
    ERROR = "error"


class MalwareScanner(Protocol):
    name: str

    def scan(self, data: bytes) -> ScanVerdict: ...


class StubScanner:
    name = "stub"

    def scan(self, data: bytes) -> ScanVerdict:
        return ScanVerdict.INFECTED if EICAR in data else ScanVerdict.CLEAN


class ClamAVScanner:
    name = "clamav"

    def __init__(self, host: str, port: int = 3310, timeout: float = 60.0) -> None:
        self._addr = (host, port)
        self._timeout = timeout

    def scan(self, data: bytes) -> ScanVerdict:
        try:
            with socket.create_connection(self._addr, timeout=self._timeout) as sock:
                sock.sendall(b"zINSTREAM\0")
                for i in range(0, len(data), 64 * 1024):
                    chunk = data[i : i + 64 * 1024]
                    sock.sendall(struct.pack("!L", len(chunk)) + chunk)
                sock.sendall(struct.pack("!L", 0))
                reply = b""
                while not reply.endswith(b"\0"):
                    part = sock.recv(4096)
                    if not part:
                        break
                    reply += part
        except OSError:
            return ScanVerdict.ERROR  # fail closed: the document is not processed
        text = reply.rstrip(b"\0").decode(errors="replace")
        if text.endswith("OK"):
            return ScanVerdict.CLEAN
        if text.endswith("FOUND"):
            return ScanVerdict.INFECTED
        return ScanVerdict.ERROR
