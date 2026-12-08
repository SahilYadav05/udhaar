"""Test doubles for the LLM and Telegram."""

import json

from udhaar.llm import LLMResult


class FakeLLM:
    """Returns scripted responses per model. A response may be a dict (sent as
    JSON), a raw string, or an Exception (raised, like an API failure)."""

    def __init__(self, responses: dict[str, list]):
        self.responses = {model: list(r) for model, r in responses.items()}
        self.calls: list[dict] = []

    def generate_json(self, model, system, prompt, schema, image=None):
        self.calls.append({"model": model, "prompt": prompt, "image": image})
        response = self.responses[model].pop(0)
        if isinstance(response, Exception):
            raise response
        text = json.dumps(response) if isinstance(response, dict) else response
        return LLMResult(text=text, model=model, input_tokens=100, output_tokens=20, latency_ms=5)


class FakeTelegram:
    def __init__(self, bot_username="UdhaarBot"):
        self.bot_username = bot_username
        self.sent: list[dict] = []
        self.files: dict[str, bytes] = {}

    def send_message(self, chat_id, text, reply_to=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_to": reply_to})

    def download_file(self, file_id):
        return self.files[file_id]
