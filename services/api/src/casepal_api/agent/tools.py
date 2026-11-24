"""The agent's two tools (brief §3). Schemas are built from the template, validated server-side."""

from __future__ import annotations

from casepal_api.agent.template_prompts import CERTAINTIES
from casepal_api.templates import CaseTemplate
from casepal_core.prompts import PromptRegistry
from casepal_llm import ToolSpec

RECORD_FACT = "record_fact"
REQUEST_DOCUMENT = "request_document"
TOOL_NAMES = frozenset({RECORD_FACT, REQUEST_DOCUMENT})
MAX_VALUE_CHARS = 2000


def tool_specs(template: CaseTemplate, prompts: PromptRegistry) -> tuple[ToolSpec, ToolSpec]:
    record = ToolSpec(
        name=RECORD_FACT,
        description=prompts.get("tool_record_fact"),
        parameters={
            "type": "object",
            "properties": {
                "key": {"type": "string", "enum": list(template.fact_keys)},
                "value": {"type": "string"},
                "certainty": {"type": "string", "enum": list(CERTAINTIES)},
            },
            "required": ["key", "value", "certainty"],
            "additionalProperties": False,
        },
    )
    request = ToolSpec(
        name=REQUEST_DOCUMENT,
        description=prompts.get("tool_request_document"),
        parameters={
            "type": "object",
            "properties": {
                "checklist_key": {"type": "string", "enum": [d.key for d in template.documents]},
            },
            "required": ["checklist_key"],
            "additionalProperties": False,
        },
    )
    return record, request
