"""A thin wrapper around the Gemini API.

The rest of the code depends only on the `LLM` protocol below, so tests and
offline evals can swap in a fake without touching the network.
"""

import time
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None  # includes "thinking" tokens: they are billed as output
    latency_ms: int


@dataclass
class Image:
    data: bytes
    mime_type: str = "image/jpeg"


class LLM(Protocol):
    def generate_json(
        self,
        model: str,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        image: Image | None = None,
    ) -> LLMResult: ...


class GeminiLLM:
    def __init__(self, api_key: str, timeout_s: float = 30):
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout_s * 1000))
        )

    def generate_json(self, model, system, prompt, schema, image=None) -> LLMResult:
        types = self._types
        contents: list[Any] = []
        if image is not None:
            contents.append(types.Part.from_bytes(data=image.data, mime_type=image.mime_type))
        contents.append(prompt)

        start = time.perf_counter()
        response = self._client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system,
                temperature=0,  # extraction, not creativity
                response_mime_type="application/json",
                response_json_schema=schema,  # constrained decoding to our schema
            ),
        )
        latency_ms = int((time.perf_counter() - start) * 1000)

        usage = response.usage_metadata
        output_tokens = None
        if usage is not None:
            output_tokens = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
        return LLMResult(
            text=response.text or "",
            model=model,
            input_tokens=usage.prompt_token_count if usage else None,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
        )
