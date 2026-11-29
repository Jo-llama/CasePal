from __future__ import annotations

import dataclasses

import pytest

from casepal_core.prompts import PromptNotFound, PromptRegistry


def test_loads_registered_prompt(prompts: PromptRegistry) -> None:
    prompt = prompts.get("smoke", "de")
    assert prompt.text.startswith("Du bist")
    assert prompts.is_authentic(prompt)


def test_modified_prompt_is_not_authentic(prompts: PromptRegistry) -> None:
    prompt = prompts.get("smoke", "de")
    tampered = dataclasses.replace(prompt, text=prompt.text + " Name: Jolanthe")
    assert not prompts.is_authentic(tampered)


@pytest.mark.parametrize("name", ["../README", "smoke.md", "Smoke", "", "a/../../etc"])
def test_rejects_path_tricks(prompts: PromptRegistry, name: str) -> None:
    with pytest.raises(PromptNotFound):
        prompts.get(name, "de")


def test_missing_prompt(prompts: PromptRegistry) -> None:
    with pytest.raises(PromptNotFound):
        prompts.get("does_not_exist", "de")
