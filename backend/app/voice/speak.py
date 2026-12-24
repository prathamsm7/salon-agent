"""Configure Tara's Deepgram voice."""

from __future__ import annotations

from deepgram.types.speak_settings_v1 import SpeakSettingsV1
from deepgram.types.speak_settings_v1provider import SpeakSettingsV1Provider_Deepgram


def speak_settings() -> SpeakSettingsV1:
    return SpeakSettingsV1(
        provider=SpeakSettingsV1Provider_Deepgram(
            type="deepgram",
            version="v2",
            model="flux-meena-en",
        )
    )
