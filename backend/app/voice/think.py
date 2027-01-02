"""Configure Tara's thinking model."""

from __future__ import annotations

from typing import Literal

from deepgram.types.think_settings_v1 import ThinkSettingsV1
from deepgram.types.think_settings_v1provider import ThinkSettingsV1Provider_Google,ThinkSettingsV1Provider_Anthropic

from app.voice.prompt import (
    AGENT_FUNCTIONS,
    orchestrator_prompt,
    refund_agent_prompt,
    system_prompt,
)

AgentRole = Literal["orchestrator", "booking", "refund"]


def think_settings(
    caller_name: str,
    recap: str,
    role: AgentRole = "booking",
) -> ThinkSettingsV1:
    if role == "orchestrator":
        prompt = orchestrator_prompt(caller_name, recap)
    elif role == "refund":
        prompt = refund_agent_prompt(caller_name, recap)
    elif role == "booking":
        prompt = system_prompt(caller_name, recap)
    else:
        raise ValueError(f"Unknown voice agent role: {role}")

    return ThinkSettingsV1(
        provider=ThinkSettingsV1Provider_Anthropic(
            type="anthropic",
            model="claude-sonnet-5-5",
        ),
        prompt=prompt,
        functions=AGENT_FUNCTIONS[role],
    )
