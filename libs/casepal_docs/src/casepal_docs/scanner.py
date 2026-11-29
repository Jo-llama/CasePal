"""Malware scanning of uploads (plaintext, before encryption).

* ``StubScanner`` (local/CI): flags the EICAR test signature, nothing else.
* ``ClamAVScanner``: clamd INSTREAM protocol over TCP (optional compose profile).
* ``DefenderQuarantineScanner`` (Azure): Defender for Storage scans a short-lived quarantine
  container on upload and writes the verdict as a blob index tag (ADR-0019, ADR-0023).
"""

from __future__ import annotations

import contextlib
import socket
import struct
import time
import uuid
from collections.abc import Callable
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


class TaggedBlobs(Protocol):
    def put(self, container: str, name: str, data: bytes) -> None: ...

    def tags(self, container: str, name: str) -> dict[str, str]: ...

    def delete(self, container: str, name: str) -> None: ...


DEFENDER_RESULT_TAG = "Malware Scanning scan result"
DEFENDER_CLEAN = "No threats found"
DEFENDER_MALICIOUS = "Malicious"


class DefenderQuarantineScanner:
    """Microsoft Defender for Storage, on-upload malware scanning (ADR-0019, ADR-0023).

    Stored originals are ciphertext, which Defender cannot scan. So the plaintext upload is put
    into the short-lived ``quarantine`` container (CMK-encrypted, private, lifecycle delete after
    one day), Defender scans it and writes the result as a blob index tag, and the blob is deleted
    right after the verdict. No verdict within ``timeout`` → ERROR (fail closed).
    """

    name = "defender"

    def __init__(
        self,
        blobs: TaggedBlobs,
        *,
        container: str = "quarantine",
        timeout: float = 180.0,
        interval: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._blobs = blobs
        self._container = container
        self._timeout = timeout
        self._interval = interval
        self._sleep = sleep
        self._clock = clock

    def scan(self, data: bytes) -> ScanVerdict:
        name = f"{uuid.uuid4().hex}.bin"
        try:
            self._blobs.put(self._container, name, data)
        except Exception:
            return ScanVerdict.ERROR
        try:
            deadline = self._clock() + self._timeout
            while self._clock() < deadline:
                try:
                    result = self._blobs.tags(self._container, name).get(DEFENDER_RESULT_TAG)
                except Exception:
                    return ScanVerdict.ERROR
                if result == DEFENDER_CLEAN:
                    return ScanVerdict.CLEAN
                if result == DEFENDER_MALICIOUS:
                    return ScanVerdict.INFECTED
                if result:
                    return ScanVerdict.ERROR  # e.g. "Scan failed" / "Scan aborted"
                self._sleep(self._interval)
            return ScanVerdict.ERROR
        finally:
            with contextlib.suppress(Exception):
                self._blobs.delete(self._container, name)
