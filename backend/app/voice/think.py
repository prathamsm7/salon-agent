"""Configure Tara's thinking model."""

from __future__ import annotations

from deepgram.types.think_settings_v1 import ThinkSettingsV1
from deepgram.types.think_settings_v1provider import ThinkSettingsV1Provider_Google

from app.voice.prompt import SALON_SUPPORT_FUNCTIONS, system_prompt

def think_settings(caller_name: str, recap: str) -> ThinkSettingsV1:
    return ThinkSettingsV1(
        provider=ThinkSettingsV1Provider_Google(
            type="google",
            model="gemini-3.1-flash-lite",
        ),
        prompt=system_prompt(caller_name, recap),
        functions=SALON_SUPPORT_FUNCTIONS,
    )
