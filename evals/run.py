"""Run the extraction evals against the real Gemini models.

    python -m evals.run                    # all cases
    python -m evals.run --tag hinglish     # only cases with this tag
    python -m evals.run --update-baseline  # accept the current numbers as the new baseline

Metrics
  intent_accuracy       right intent (no answer counts as wrong)
  amount_accuracy       right total, to the paisa
  split_accuracy        right payer AND everyone's share within ₹1, after running the
                        model's answer through the same name resolution and split
                        code the bot uses: this is "would the ledger be right?"
  ambiguous_not_saved   for deliberately unclear messages: the bot did NOT save a guess

Exits with status 1 if any metric drops more than `tolerance` below evals/baseline.json.
"""

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from udhaar import money
from udhaar.config import get_settings
from udhaar.extraction import Extraction, Intent
from udhaar.extractor import Extractor, LLMUnavailable, Outcome
from udhaar.llm import GeminiLLM, Image
from udhaar.memory import Person, is_everyone, resolve

HERE = Path(__file__).parent
CASES = HERE / "cases.jsonl"
BASELINE = HERE / "baseline.json"
RESULTS = HERE / "results" / "latest.json"

# The pretend group every case runs in (cases may override).
MEMBERS = ["Sahil", "Rahul Sharma", "Aman", "Priya", "Rohit", "Neha"]
ALIASES = {"Rahul Sharma": ["RK", "rahul bhai"], "Priya": ["pri"]}
SENDER = "Sahil"
METRICS = ["intent_accuracy", "amount_accuracy", "split_accuracy", "ambiguous_not_saved"]


def load_cases(tag: str | None, limit: int | None) -> list[dict]:
    lines = CASES.read_text(encoding="utf-8").splitlines()
    cases = [json.loads(line) for line in lines if line.strip()]
    if tag:
        cases = [c for c in cases if tag in c.get("tags", [])]
    return cases[:limit] if limit else cases


def group_for(case: dict) -> tuple[list[Person], Person]:
    names = case.get("members", MEMBERS)
    aliases = case.get("aliases", ALIASES)
    people = [Person(i, name, aliases.get(name, [])) for i, name in enumerate(names, 1)]
    sender = next(p for p in people if p.name == case.get("sender", SENDER))
    return people, sender


def ledger_effect(e: Extraction, people: list[Person], sender: Person):
    """(payer name, {name: ₹ share}) exactly as the bot would record it.

    Raises ValueError if a name cannot be resolved (the bot would create a new
    member there, which for this fixed group means a wrong answer).
    """
    names = {p.id: p.name for p in people}

    def who(name: str) -> Person:
        person = resolve(name, people, sender)
        if person is None:
            raise ValueError(f"unknown person {name!r}")
        return person

    payer = who(e.payer)
    if e.intent == Intent.settle_up:
        return payer.name, {who(e.participants[0]).name: e.amount}
    participants: list[Person] = []
    for name in e.participants:
        participants.extend(people if is_everyone(name) else [who(name)])
    shares = {who(s.name).id: s.value for s in e.shares}
    split = money.compute_shares(
        money.to_paise(e.amount), e.split_type.value, [p.id for p in participants], shares
    )
    return payer.name, {names[m]: v / 100 for m, v in split.items() if v}


def run_case(extractor: Extractor, case: dict) -> dict:
    people, sender = group_for(case)
    outcome: Outcome | None = None
    for attempt in range(3):  # ride out rate limits / transient API errors
        try:
            if "image" in case:
                image = Image((HERE / case["image"]).read_bytes(), "image/png")
                outcome = extractor.from_receipt(image, case.get("caption"), people, sender)
            else:
                outcome = extractor.from_text(case["text"], people, sender)
            break
        except LLMUnavailable as exc:
            error = str(exc)
            time.sleep(10 * (attempt + 1))
    result = {"id": case["id"], "tags": case.get("tags", [])}
    if outcome is None:
        return {**result, "api_error": error, "scores": score(case, None, people, sender)}
    e = outcome.extraction
    result.update(
        predicted=e.model_dump(mode="json", exclude_defaults=True) if e else None,
        attempts=[a.__dict__ for a in outcome.attempts],
        escalated=outcome.escalated,
        scores=score(case, e, people, sender),
    )
    return result


def score(case: dict, e: Extraction | None, people, sender) -> dict:
    if case.get("expect_unsure"):
        saved = e is not None and e.intent in (Intent.add_expense, Intent.settle_up)
        return {"ambiguous_not_saved": not saved}
    expected = case["expected"]
    scores = {"intent_accuracy": e is not None and e.intent.value == expected["intent"]}
    if "amount" in expected:
        scores["amount_accuracy"] = (
            e is not None and e.amount is not None and abs(e.amount - expected["amount"]) < 0.01
        )
    if "split" in expected:
        ok = False
        if scores["intent_accuracy"]:
            try:
                payer, split = ledger_effect(e, people, sender)
                ok = (
                    payer == expected["payer"]
                    and split.keys() == expected["split"].keys()
                    and all(abs(split[k] - v) <= 1 for k, v in expected["split"].items())
                )
            except (ValueError, money.SplitError):
                ok = False
        scores["split_accuracy"] = ok
    return scores


def summarize(results: list[dict]) -> dict:
    metrics = {}
    for name in METRICS:
        values = [r["scores"][name] for r in results if name in r["scores"]]
        metrics[name] = round(sum(values) / len(values), 3) if values else None
        metrics[f"{name}_n"] = len(values)

    usage: dict[str, dict] = {}
    for r in results:
        for a in r.get("attempts", []):
            u = usage.setdefault(a["model"], {"calls": 0, "accepted": 0, "input_tokens": 0,
                                              "output_tokens": 0, "latency_ms": 0})  # fmt: skip
            u["calls"] += 1
            u["accepted"] += a["ok"]
            u["input_tokens"] += a["input_tokens"] or 0
            u["output_tokens"] += a["output_tokens"] or 0
            u["latency_ms"] += a["latency_ms"]
    for u in usage.values():
        u["avg_latency_ms"] = round(u.pop("latency_ms") / u["calls"])
    text_cases = [r for r in results if "receipt" not in r["tags"] and "attempts" in r]
    return {
        "metrics": metrics,
        "escalation_rate": round(sum(r["escalated"] for r in text_cases) / len(text_cases), 3)
        if text_cases
        else None,
        "api_errors": sum("api_error" in r for r in results),
        "usage_by_model": usage,
    }


def check_baseline(metrics: dict) -> list[str]:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    tolerance = baseline.get("tolerance", 0.0)
    failures = []
    for name in METRICS:
        floor = baseline.get(name)
        if floor is not None and metrics[name] is not None and metrics[name] < floor - tolerance:
            failures.append(f"{name}: {metrics[name]:.3f} < baseline {floor:.3f} - {tolerance}")
    return failures


def git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, check=True)  # fmt: skip
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--tag")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is not set", file=sys.stderr)
        return 2
    extractor = Extractor(
        GeminiLLM(settings.gemini_api_key),
        settings.light_model,
        settings.strong_model,
        settings.escalate_below_confidence,
    )
    cases = load_cases(args.tag, args.limit)
    print(f"Running {len(cases)} cases (light={settings.light_model}, "
          f"strong={settings.strong_model}) ...")  # fmt: skip
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda c: run_case(extractor, c), cases))

    summary = summarize(results)
    print("\nFailures:")
    for r in results:
        bad = [k for k, ok in r["scores"].items() if not ok]
        if bad:
            print(f"  {r['id']:<6} {', '.join(bad):<40} got: {r.get('predicted')}")
    print("\nMetrics:")
    m = summary["metrics"]
    for name in METRICS:
        value = "n/a" if m[name] is None else f"{m[name]:.1%}"
        print(f"  {name:<22} {value:>7}  (n={m[name + '_n']})")
    print(f"  escalation_rate        {summary['escalation_rate']}")
    print(f"  api_errors             {summary['api_errors']}")
    print("\nUsage by model:")
    for model, u in summary["usage_by_model"].items():
        print(f"  {model}: {u}")

    RESULTS.parent.mkdir(exist_ok=True)
    report = {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "light_model": settings.light_model,
        "strong_model": settings.strong_model,
        "full_run": not (args.tag or args.limit),
        **summary,
        "cases": results,
    }
    RESULTS.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWrote {RESULTS.relative_to(HERE.parent)}")

    if args.update_baseline:
        if args.tag or args.limit:
            print("Refusing to update the baseline from a partial run.", file=sys.stderr)
            return 2
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        baseline.update({name: m[name] for name in METRICS})
        BASELINE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        print("Baseline updated.")
        return 0

    failures = check_baseline(m) if not (args.tag or args.limit) else []
    if failures:
        print("\nREGRESSION:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    print("\nNo regression against the baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
