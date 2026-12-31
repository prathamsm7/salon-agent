import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.voice.deepgram_session import DeepgramSalonSession
from app.voice.prompt import refund_agent_prompt
from app.voice.think import think_settings


class AgentModeTests(unittest.TestCase):
    def test_orchestrator_only_has_routing_tools(self):
        settings = think_settings("Tara", "", "orchestrator")
        names = {function.name for function in settings.functions or []}

        self.assertEqual(
            names,
            {"handoff_to_booking", "handoff_to_refund", "end_session"},
        )

    def test_booking_agent_cannot_cancel_bookings(self):
        settings = think_settings("Tara", "", "booking")
        names = {function.name for function in settings.functions or []}

        self.assertIn("book_appointment", names)
        self.assertIn("return_to_orchestrator", names)
        self.assertNotIn("cancel_appointment", names)
        self.assertNotIn("demo_refund_response", names)

    def test_refund_agent_has_only_cancellation_and_refund_tools(self):
        settings = think_settings("Tara", "", "refund")
        names = {function.name for function in settings.functions or []}

        self.assertEqual(
            names,
            {
                "list_bookings",
                "cancel_appointment",
                "withdraw_cancellation",
                "check_refund_status",
                "get_booking_policy",
                "get_cancellation_policy",
                "get_refund_quote",
                "return_to_orchestrator",
                "end_session",
            },
        )
        prompt = refund_agent_prompt("Tara", "")
        self.assertIn("Do not claim a cancellation or wallet refund before the tool confirms it", prompt)

    def test_update_think_accepts_each_agent_configuration(self):
        from deepgram.agent.v1.types import AgentV1UpdateThink

        for role in ("orchestrator", "booking", "refund"):
            update = AgentV1UpdateThink(think=think_settings("Tara", "", role))
            self.assertEqual(update.type, "UpdateThink")

    def test_listen_settings_match_v2_provider_schema(self):
        session = DeepgramSalonSession(
            None,
            None,
            user_id=1,
            user_name="Tara",
            conversation_id=1,
        )
        provider = session._settings().model_dump(exclude_none=True)["agent"]["listen"]["provider"]

        self.assertEqual(provider["version"], "v2")
        self.assertEqual(provider["model"], "flux-general-multi")
        self.assertEqual(provider["language_hints"], ["en", "hi"])
        self.assertEqual(provider["eot_timeout_ms"], 5000)
        self.assertIn("haircut", provider["keyterms"])
        self.assertNotIn("smart_format", provider)

    def test_refund_handoff_and_return(self):
        session = DeepgramSalonSession(
            None,
            None,
            user_id=1,
            user_name="Tara",
            conversation_id=1,
        )

        class FakeAgent:
            def __init__(self):
                self.updates = []
                self.responses = []

            def send_update_think(self, message):
                self.updates.append(message)

            def send_function_call_response(self, message):
                self.responses.append(message)

        agent = FakeAgent()
        session.agent = agent

        def function(name, arguments):
            return SimpleNamespace(
                name=name,
                arguments=arguments,
                id=f"call-{name}",
            )

        with patch("app.voice.deepgram_session.log_action"):
            session._handle_function_call(
                "orchestrator",
                function("handoff_to_refund", {"request_summary": "Cancel my appointment"}),
            )
            self.assertEqual(session._active_agent_role, "orchestrator")
            self.assertEqual(len(agent.updates), 1)
            self.assertEqual(agent.responses, [])
            self.assertEqual(session._pending_agent_role, "refund")
            session._on_message_inner(SimpleNamespace(type="ThinkUpdated"))
            self.assertEqual(session._active_agent_role, "refund")
            self.assertEqual(agent.responses[-1].name, "handoff_to_refund")
            self.assertIsNone(session._pending_agent_role)

            session._handle_function_call(
                "refund",
                function("return_to_orchestrator", {"summary": "Cancellation status confirmed"}),
            )
            self.assertEqual(session._active_agent_role, "refund")
            self.assertEqual(len(agent.updates), 2)
            self.assertEqual(agent.responses[-1].name, "handoff_to_refund")
            self.assertEqual(session._pending_agent_role, "orchestrator")
            session._on_message_inner(SimpleNamespace(type="ThinkUpdated"))
            self.assertEqual(session._active_agent_role, "orchestrator")
            self.assertIsNone(session._pending_agent_role)
            self.assertEqual(agent.responses[-1].name, "return_to_orchestrator")


if __name__ == "__main__":
    unittest.main()
