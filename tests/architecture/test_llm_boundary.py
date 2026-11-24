"""Static rules that keep the LLM boundary in one place (ADR-0002).

1. Only ``libs/casepal_llm/src`` may import a model SDK or HTTP-call a model endpoint.
2. Only ``casepal_llm`` may import ``casepal_llm.backends`` (tests of casepal_llm excepted).
3. Each ``seal_*`` method may only be called where that provenance is produced.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCANNED = ["libs", "services", "tests", "conftest.py"]
LLM_SRC = REPO / "libs" / "casepal_llm" / "src"
LLM_TESTS = REPO / "libs" / "casepal_llm" / "tests"

FORBIDDEN_MODULES = (
    "openai",
    "anthropic",
    "azure.ai.inference",
    "azure.ai.openai",
    "langchain",
    "langchain_openai",
    "litellm",
    "llama_index",
    "google.generativeai",
    "google.genai",
    "mistralai",
    "cohere",
    "ollama",
)
FORBIDDEN_STRINGS = ("openai.azure.com", "/chat/completions", "/embeddings", "api.openai.com")

# seal method -> path prefixes (relative to repo) allowed to call it
SEAL_ALLOWED: dict[str, tuple[str, ...]] = {
    "register_static": (
        "libs/casepal_core/src/casepal_core/prompts.py",
        "libs/casepal_core/tests/",
        "services/api/src/casepal_api/agent/template_prompts.py",  # config/templates only
        "services/api/src/casepal_api/analysis/prompts.py",  # config/legal/issues only
        "services/api/tests/",
    ),
    "seal_pseudonymised": (
        "services/pseudonymizer/",
        "libs/casepal_core/src/casepal_core/sealed.py",
        "libs/casepal_core/tests/",
        "libs/casepal_llm/tests/",
        "services/api/tests/",  # simulates pseudonymiser output at the gate
        "libs/casepal_legal/tests/",  # simulates a pseudonymised retrieval query
        "tests/leak/",
        "tests/eval/",  # eval cases are written pseudonymised
    ),
    "seal_model_output": (
        "libs/casepal_llm/src/",
        "libs/casepal_core/src/casepal_core/sealed.py",
        "libs/casepal_core/tests/",
        "libs/casepal_llm/tests/",
    ),
    "seal_public_legal": (
        "libs/casepal_legal/",
        "tests/eval/",  # embeds the public statute snapshot for the eval index
        "libs/casepal_core/src/casepal_core/sealed.py",
        "libs/casepal_core/tests/",
        "libs/casepal_llm/tests/",
    ),
}


def _python_files() -> Iterator[Path]:
    for entry in SCANNED:
        path = REPO / entry
        if path.is_file():
            yield path
        elif path.is_dir():
            for file in path.rglob("*.py"):
                if ".venv" not in file.parts and "node_modules" not in file.parts:
                    yield file


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def _imports(tree: ast.AST) -> Iterator[tuple[str, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module, node.lineno
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name | ast.Attribute)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in ("import_module", "__import__")
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            yield node.args[0].value, node.lineno


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


FILES = sorted(_python_files())
THIS_FILE = Path(__file__).resolve()


def test_scanner_finds_files() -> None:
    rels = {_rel(f) for f in FILES}
    assert "libs/casepal_llm/src/casepal_llm/backends/azure.py" in rels
    assert len(FILES) > 10


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_model_sdks_only_in_casepal_llm(path: Path) -> None:
    if LLM_SRC in path.parents:
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = [
        f"{_rel(path)}:{line} imports {module}"
        for module, line in _imports(tree)
        if any(_matches(module, forbidden) for forbidden in FORBIDDEN_MODULES)
    ]
    if path != THIS_FILE:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for needle in FORBIDDEN_STRINGS:
                    if needle in node.value:
                        violations.append(f"{_rel(path)}:{node.lineno} contains {needle!r}")
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_backends_only_used_inside_casepal_llm(path: Path) -> None:
    if LLM_SRC in path.parents or LLM_TESTS in path.parents or path.name == "conftest.py":
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = [
        f"{_rel(path)}:{line} imports {module}"
        for module, line in _imports(tree)
        if _matches(module, "casepal_llm.backends")
    ]
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_llm_test_doubles_only_in_tests(path: Path) -> None:
    rel = _rel(path)
    if "/tests/" in f"/{rel}" or rel == "conftest.py":
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = [
        f"{rel}:{line} imports {module}"
        for module, line in _imports(tree)
        if _matches(module, "casepal_llm.testing")
    ]
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_sealing_only_where_provenance_is_produced(path: Path) -> None:
    if path == THIS_FILE:
        return
    rel = _rel(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in SEAL_ALLOWED
            and not rel.startswith(SEAL_ALLOWED[node.attr])
        ):
            violations.append(f"{rel}:{node.lineno} uses {node.attr}")
    assert not violations, "\n".join(violations)


LEGAL_BACKENDS = (
    "casepal_legal.index.memory",
    "casepal_legal.index.pg",
    "casepal_legal.index.azure",
)
LEGAL_BACKEND_ALLOWED = (
    "libs/casepal_legal/",
    "services/api/migrations/",  # creates the legal schema from the versioned statements
    "services/api/tests/",
    "tests/leak/",
    "tests/eval/",
)


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_search_backends_only_inside_casepal_legal(path: Path) -> None:
    """Everything else queries the legal index through Retriever, which takes sealed queries
    only, so no raw case text can reach the search service (ADR-0020)."""
    rel = _rel(path)
    if rel.startswith(LEGAL_BACKEND_ALLOWED):
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    violations = [
        f"{rel}:{line} imports {module}"
        for module, line in _imports(tree)
        if any(_matches(module, backend) for backend in LEGAL_BACKENDS)
    ]
    assert not violations, "\n".join(violations)
