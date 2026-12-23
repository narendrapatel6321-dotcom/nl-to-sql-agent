import json

from src.config import LLMResponse


def intent(ambiguous: bool) -> str:
    return json.dumps({
        "confidence": 0.9, "needs_confirmation": ambiguous, "paraphrased_spec": "Count orders",
        "assumptions_made": [], "clarifying_choices": ["all", "delivered"] if ambiguous else None,
        "resolved_query": "Count all orders"})


class Mock:
    """Scripted replies; records every (system, user) call."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def complete(self, system, user):
        self.calls.append((system, user))
        return LLMResponse(self.replies.pop(0), "mock", 10, 5, 0.0)
