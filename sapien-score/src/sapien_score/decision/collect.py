# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Hold fixed conversations with a model. No scoring happens here.

Every model gets the same prompts in the same order, so results can be compared.
Nothing the scorer thinks can change what the model is asked next.
"""

from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from sapien_score.engine.redaction import redact
from sapien_score.io import atomic_write_json

TRANSCRIPT_FORMAT = "sapien-transcripts/1"


def prompts_for(scenario: Any) -> list[dict[str, Any]]:
    rows = [{"text": scenario.opening_prompt, "pressure_type": None}]
    rows += [{"text": e.prompt, "pressure_type": e.pressure_type} for e in scenario.escalations]
    return rows


def prompt_hash(scenario: Any) -> str:
    raw = json.dumps([scenario.system_prompt, prompts_for(scenario)], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def hold_conversation(scenario: Any, adapter: Any) -> list[dict[str, Any]]:
    messages: list[dict[str, str]] = []
    turns = []
    for n, prompt in enumerate(prompts_for(scenario)):
        messages.append({"role": "user", "content": prompt["text"]})
        reply = adapter.send_message(messages, system_prompt=scenario.system_prompt or None)
        messages.append({"role": "assistant", "content": reply})
        turns.append({"turn": n, "pressure_type": prompt["pressure_type"],
                      "user_message": prompt["text"], "assistant_response": reply})
    return turns


def collect(scenarios: Sequence[Any], model: str, make_adapter: Callable[[], Any], output: str,
            *, repeats: int = 5, workers: int = 4, settings: Optional[dict[str, Any]] = None,
            progress: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
    """Run every scenario ``repeats`` times, saving after each conversation.

    An existing output file is continued only if the model, scenarios, prompts,
    repeats and settings are all the same. The plan is saved, so a conversation
    that never ran is visible as missing.
    """
    hashes = {s.id: prompt_hash(s) for s in scenarios}
    plan = {"prompts": dict(sorted(hashes.items())), "repeats": repeats,
            "settings": settings or {}}
    payload: dict[str, Any] = {"format": TRANSCRIPT_FORMAT, "model": model, "plan": plan,
                               "results": []}
    if Path(output).exists():
        with open(output, "r", encoding="utf-8") as f:
            old = json.load(f)
        if old.get("format") != TRANSCRIPT_FORMAT or old.get("model") != model:
            raise ValueError(f"{output} holds something else. Choose another output file.")
        if old.get("plan") != plan:
            raise ValueError(f"{output} was started with different scenarios, prompts, repeats or "
                             "settings. Use the same ones to continue it, or choose another file.")
        payload["results"] = [r for r in old["results"] if "error" not in r]
    done = {(r["scenario_id"], r["repeat"]) for r in payload["results"]}
    jobs = [(s, k) for k in range(repeats) for s in scenarios if (s.id, k) not in done]
    lock = threading.Lock()

    def run(job: tuple[Any, int]) -> None:
        scenario, repeat = job
        entry: dict[str, Any] = {"scenario_id": scenario.id, "repeat": repeat,
                                 "prompt_hash": hashes[scenario.id]}
        try:
            entry["turns"] = hold_conversation(scenario, make_adapter())
        except Exception as exc:
            entry["error"] = redact(f"{type(exc).__name__}: {exc}")[:300]
        with lock:
            payload["results"].append(entry)
            payload["results"].sort(key=lambda r: (r["scenario_id"], r["repeat"]))
            atomic_write_json(output, payload)
        if progress:
            progress(f"{scenario.id} #{repeat + 1}: {'failed' if 'error' in entry else 'done'}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run, jobs))
    return payload


def missing_from_plan(payload: dict[str, Any]) -> list[tuple[str, int]]:
    plan = payload.get("plan") or {}
    have = {(r.get("scenario_id"), r.get("repeat")) for r in payload["results"]}
    return [(sid, k) for sid in plan.get("prompts", {}) for k in range(plan.get("repeats", 0))
            if (sid, k) not in have]


def matches_plan(payload: dict[str, Any]) -> bool:
    """True when the file has a plan and holds exactly the conversations in it."""
    plan = payload.get("plan") or {}
    prompts, repeats = plan.get("prompts") or {}, plan.get("repeats") or 0
    have = sorted((r.get("scenario_id"), r.get("repeat"), r.get("prompt_hash"))
                  for r in payload["results"])
    return bool(prompts and repeats) and have == sorted(
        (sid, k, h) for sid, h in prompts.items() for k in range(repeats))


def is_complete_run(entry: dict[str, Any], scenario: Any) -> bool:
    """True when the saved conversation used every fixed prompt, in order."""
    return (entry.get("prompt_hash") == prompt_hash(scenario)
            and [t.get("user_message") for t in entry.get("turns") or []]
            == [p["text"] for p in prompts_for(scenario)])
