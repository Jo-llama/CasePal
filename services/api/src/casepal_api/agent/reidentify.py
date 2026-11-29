"""Re-identification at display time only (ADR-0005).

Model output contains pseudonym tokens. For the client's own view they are replaced with the
real values; for streams, text is held back while a token might still be incomplete, so the client
never sees "[PERS" followed later by "ON_1]".
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from casepal_core.pii import TOKEN_PATTERN

_MAX_TOKEN = 48
_PARTIAL = re.compile(r"\[[A-Z_]*\d*$")


def reidentify(text: str, mapping: Mapping[str, str]) -> str:
    """Unknown tokens (e.g. invented by the model) stay visible as they are."""
    return TOKEN_PATTERN.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)


class StreamReidentifier:
    def __init__(self, mapping: Mapping[str, str]) -> None:
        self._mapping = mapping
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        cut = len(self._buffer)
        partial = _PARTIAL.search(self._buffer[-_MAX_TOKEN:])
        if partial is not None:
            cut = len(self._buffer) - (len(self._buffer[-_MAX_TOKEN:]) - partial.start())
        ready, self._buffer = self._buffer[:cut], self._buffer[cut:]
        return reidentify(ready, self._mapping)

    def flush(self) -> str:
        ready, self._buffer = self._buffer, ""
        return reidentify(ready, self._mapping)
