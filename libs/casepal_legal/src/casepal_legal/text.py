"""Text helpers: HTML to text, splitting long texts into windows, tokens for keyword search."""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser

_BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "dd", "dt", "table"}
_SKIP = {"script", "style", "template", "head"}


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextParser()
    parser.feed(html)
    parser.close()
    return clean("".join(parser.parts))


def clean(text: str) -> str:
    """Collapse spaces inside lines, keep paragraph breaks, drop empty lines."""
    text = unicodedata.normalize("NFC", text).replace("\xa0", " ")
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=[A-ZÄÖÜ(0-9„\"])")


def windows(text: str, max_chars: int = 1800) -> list[str]:
    """Split on paragraphs, then sentences; never cut inside a sentence unless it is huge."""
    pieces: list[str] = []
    for para in clean(text).split("\n"):
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        for sentence in _SENTENCE.split(para):
            while len(sentence) > max_chars:
                pieces.append(sentence[:max_chars])
                sentence = sentence[max_chars:]
            pieces.append(sentence)
    out: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + 1 + len(piece) > max_chars:
            out.append(current)
            current = piece
        else:
            current = f"{current}\n{piece}" if current else piece
    if current:
        out.append(current)
    return out


_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_TOKEN = re.compile(r"[a-z0-9äöüß]+")
_PSEUDONYM_TOKEN = re.compile(r"\[[A-Z][A-Z_]*_\d+\]")

# Short German stop-word list for the in-memory index (Postgres and Azure use their analysers).
STOP_WORDS = frozenset(
    [
        "der",
        "die",
        "das",
        "den",
        "dem",
        "des",
        "ein",
        "eine",
        "einer",
        "eines",
        "einem",
        "einen",
        "und",
        "oder",
        "nicht",
        "ist",
        "sind",
        "war",
        "wurde",
        "werden",
        "wird",
        "zu",
        "zur",
        "zum",
        "im",
        "in",
        "am",
        "an",
        "auf",
        "aus",
        "bei",
        "mit",
        "nach",
        "von",
        "vor",
        "für",
        "über",
        "unter",
        "durch",
        "als",
        "auch",
        "es",
        "sie",
        "er",
        "ich",
        "wir",
        "ihr",
        "hat",
        "haben",
        "hatte",
        "sein",
        "seine",
        "ihre",
        "so",
        "wie",
        "wenn",
        "dass",
        "daß",
        "ob",
        "nur",
        "noch",
        "schon",
        "kann",
        "können",
        "muss",
        "soll",
        "sich",
    ]
)


def tokens(text: str) -> list[str]:
    text = _PSEUDONYM_TOKEN.sub(" ", text).casefold()
    return [
        t.translate(_FOLD)
        for t in _TOKEN.findall(text)
        if t not in STOP_WORDS and (len(t) > 1 or t.isdigit())
    ]


def keyword_query(text: str) -> str:
    """The query text for keyword search: pseudonym tokens carry no legal meaning."""
    return one_line(_PSEUDONYM_TOKEN.sub(" ", text))
