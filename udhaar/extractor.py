"""Turn a message (or a bill photo) into a validated Extraction, routing between models.

Routing policy (the cost-aware part):
  text  -> light model first; escalate to the strong model only if the light
           model's output is not valid JSON, breaks a business rule, or has
           confidence below the threshold.
  photo -> strong multimodal model directly (reading bills is the hard case).
Slash commands never reach this module at all (see router.py).

Every call is recorded as an Attempt (model, tokens, latency, ok/error) so the
caller can log it and we can measure what the routing costs.
"""

from dataclasses import dataclass, field

from pydantic import ValidationError

from udhaar import prompts
from udhaar.extraction import Extraction, problems
from udhaar.llm import LLM, Image
from udhaar.memory import Person, relevant_people

SCHEMA = Extraction.model_json_schema()


class LLMUnavailable(Exception):
    """Every model call failed at the API level (network, quota, 5xx).

    Raised so the job queue retries later, instead of telling the user we
    could not understand a message we never actually read.
    """


@dataclass
class Attempt:
    model: str
    purpose: str
    ok: bool
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    error: str | None = None


@dataclass
class Outcome:
    extraction: Extraction | None  # the accepted result, or None
    best_guess: Extraction | None = None  # valid but low-confidence, to show the user
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def escalated(self) -> bool:
        return len(self.attempts) > 1


class Extractor:
    def __init__(self, llm: LLM, light_model: str, strong_model: str, min_confidence: float):
        self.llm = llm
        self.light_model = light_model
        self.strong_model = strong_model
        self.min_confidence = min_confidence

    def from_text(self, text: str, people: list[Person], sender: Person | None) -> Outcome:
        context = relevant_people(text, people, sender)
        prompt = prompts.text_prompt(text, context, sender)
        return self._run([self.light_model, self.strong_model], prompt, None, "text")

    def from_receipt(
        self, image: Image, caption: str | None, people: list[Person], sender: Person | None
    ) -> Outcome:
        context = relevant_people(caption or "", people, sender)
        prompt = prompts.receipt_prompt(caption, context, sender)
        return self._run([self.strong_model], prompt, image, "receipt")

    def _run(self, models: list[str], prompt: str, image: Image | None, purpose: str) -> Outcome:
        outcome = Outcome(extraction=None)
        api_failures = 0
        for model in models:
            try:
                result = self.llm.generate_json(
                    model, prompts.SYSTEM_PROMPT, prompt, SCHEMA, image=image
                )
            except Exception as exc:  # network / quota / server error
                api_failures += 1
                outcome.attempts.append(
                    Attempt(model, purpose, ok=False, latency_ms=0, error=f"api: {exc}"[:500])
                )
                continue

            attempt = Attempt(
                model,
                purpose,
                ok=False,
                latency_ms=result.latency_ms,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
            outcome.attempts.append(attempt)
            try:
                extraction = Extraction.model_validate_json(result.text)
            except ValidationError as exc:
                attempt.error = f"invalid: {exc.errors()[0]['msg']}"[:500]
                continue
            issues = problems(extraction)
            if issues:
                attempt.error = "rules: " + "; ".join(issues)
                continue
            if extraction.confidence < self.min_confidence:
                attempt.error = f"low confidence {extraction.confidence:.2f}"
                outcome.best_guess = extraction
                continue

            attempt.ok = True
            outcome.extraction = extraction
            return outcome

        if api_failures == len(models):
            raise LLMUnavailable(outcome.attempts[-1].error)
        return outcome
