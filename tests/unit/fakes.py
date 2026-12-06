"""Stand-ins for Groq and the Guardian Relay so unit tests never hit the network."""

from types import SimpleNamespace


def groq_chunks(*pieces):
    """Build streamed chat-completion chunks carrying the given text pieces."""
    return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=p))]) for p in pieces]


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)  # one list of text pieces per call
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        pieces = self.replies.pop(0) if self.replies else ["OK."]

        async def stream():
            for chunk in groq_chunks(*pieces):
                yield chunk
        return stream()


class FakeGroqClient:
    def __init__(self, replies):
        self.chat = SimpleNamespace(completions=FakeCompletions(replies))


class FakeRelay:
    def __init__(self, state=None):
        self.state = state
        self.triggered = []

    async def trigger_emergency_protocol(self, contacts=None):
        self.triggered.append(contacts)
        if self.state is not None:
            self.state.call_active = True

    async def send_evidence_link(self, *a, **k):
        pass
