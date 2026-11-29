"""Versioned prompts loaded from the repository's ``prompts/<locale>/<name>.md`` files.

A ``TrustedPrompt`` is static text written by us. The LLM wrapper re-checks every prompt against
the registry, so a prompt cannot be built from runtime data. Prompts are composed with case
content by concatenating message parts, never by string formatting.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

_NAME = re.compile(r"^[a-z0-9_]+(/[a-z0-9_]+)*$")
_LOCALE = re.compile(r"^[a-z]{2}$")


@dataclass(frozen=True, slots=True)
class TrustedPrompt:
    name: str
    locale: str
    text: str = field(repr=False)
    sha256: str


class PromptNotFound(LookupError):
    pass


class PromptRegistry:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._cache: dict[tuple[str, str], TrustedPrompt] = {}
        self._static: dict[tuple[str, str], TrustedPrompt] = {}

    def register_static(self, name: str, text: str, locale: str = "de") -> TrustedPrompt:
        """Register text derived from *configuration files* at startup (e.g. a case-type
        template rendered as instructions). Never call this with runtime or case data — the
        architecture test limits who may call it."""
        if not _NAME.fullmatch(name) or not _LOCALE.fullmatch(locale):
            raise PromptNotFound("invalid prompt name or locale")
        key = (name, locale)
        existing = self._static.get(key)
        if existing is not None and existing.text != text:
            raise ValueError("static prompt already registered with different text")
        prompt = TrustedPrompt(name, locale, text, hashlib.sha256(text.encode()).hexdigest())
        self._static[key] = prompt
        return prompt

    def get(self, name: str, locale: str = "de") -> TrustedPrompt:
        if not _NAME.fullmatch(name) or not _LOCALE.fullmatch(locale):
            raise PromptNotFound("invalid prompt name or locale")
        key = (name, locale)
        cached = self._static.get(key) or self._cache.get(key)
        if cached is not None:
            return cached
        path = (self._root / locale / f"{name}.md").resolve()
        if self._root not in path.parents or not path.is_file():
            raise PromptNotFound(f"prompt {locale}/{name} not found")
        text = path.read_text(encoding="utf-8")
        prompt = TrustedPrompt(name, locale, text, hashlib.sha256(text.encode()).hexdigest())
        self._cache[key] = prompt
        return prompt

    def is_authentic(self, prompt: TrustedPrompt) -> bool:
        if type(prompt) is not TrustedPrompt:
            return False
        try:
            registered = self.get(prompt.name, prompt.locale)
        except PromptNotFound:
            return False
        return registered.text == prompt.text and registered.sha256 == prompt.sha256
