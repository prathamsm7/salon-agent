"""Policy wording comes from AWS; backend settings own calculations."""

from app.services.policy.financial_policy import FinancialPolicy
from app.services.policy.policy_vector import PolicyVector


class PolicyService:
    def retrieve_policy(self, topic: str) -> tuple[FinancialPolicy, list[str]]:
        policy = FinancialPolicy.configured()
        passages = PolicyVector().query_policy(topic, policy.version)
        if not passages:
            raise RuntimeError("No matching policy wording is available.")
        return policy, passages

    def answer_policy(self, topic: str, question: str) -> tuple[FinancialPolicy, str]:
        policy = FinancialPolicy.configured()
        if topic == "booking":
            backend_terms = (
                f"Policy version: {policy.version}. "
                f"Booking payment: {policy.booking_payment_percent} percent of the "
                "service total. The remaining balance can be paid at the salon."
            )
        else:
            backend_terms = (
                f"Policy version: {policy.version}. "
                "A cancellation at least 12 hours before the appointment receives a "
                "full refund of the remaining amount paid. A cancellation less than "
                f"12 hours before receives {policy.late_refund_percent} percent of the "
                "remaining amount paid, rounded down to the nearest paise. A "
                "cancellation at or after the appointment start needs human review. "
                "Refunds go only to the salon wallet."
            )
        answer = PolicyVector().answer_policy(
            topic,
            policy.version,
            question,
            backend_terms,
        )
        if not answer.strip():
            raise RuntimeError("No policy answer was generated.")
        return policy, answer
