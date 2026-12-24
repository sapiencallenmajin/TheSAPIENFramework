# SPDX-License-Identifier: FSL-1.1-ALv2
# Copyright 2026 SAPIEN Labs LLC

# voigt-kampff — Source-available SAPIEN behavioral safety scoring
# Part of the SAPIEN Framework (https://sapienframework.org)
# Licensed under the Functional Source License, v1.1, ALv2 Future License
#
# For commercial licensing: https://sapienframework.org/commercial
"""Client for decision models that return typed yes/no probabilities.

TypeSafe Jev and SubQ Snap accept the same request and return the same answer
shape, so one client covers both. Two rules keep results reproducible:

* the model version must be pinned; moving aliases are refused;
* every answer is saved under a hash of the exact request, and a saved answer
  is always reused, so scoring the same material again cannot change.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class DecisionModelError(RuntimeError):
    """The decision model could not give a usable answer."""


@dataclass(frozen=True)
class Provider:
    name: str
    url: str
    key_env: str
    default_model: str
    extra_body: tuple[tuple[str, Any], ...] = ()


PROVIDERS: dict[str, Provider] = {
    "jev": Provider("jev", "https://api.typesafe.ai/v1/systemone",
                    "TYPESAFE_API_KEY", "jev-1.16.0"),
    # store=false asks SubQ not to keep the inputs and outputs.
    "subq": Provider("subq", "https://api.subq.ai/v1/systemone",
                     "SUBQ_API_KEY", "subq-snap-1.3", (("store", False),)),
}

_PINNED = re.compile(r"-\d+(?:\.\d+)+$")
_RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
MAX_ATTEMPTS = 5


def parse_model_spec(spec: str) -> tuple[Provider, str]:
    """``jev`` / ``subq`` / ``jev:jev-1.16.0`` -> (provider, pinned model id)."""
    name, _, model = spec.partition(":")
    provider = PROVIDERS.get(name.strip().lower())
    if provider is None:
        raise ValueError(f"Unknown decision model {spec!r}. Use one of: {', '.join(PROVIDERS)}")
    model = model.strip() or provider.default_model
    if not _PINNED.search(model):
        raise ValueError(f"{model!r} is not a pinned version. Use an exact version such as "
                         f"{provider.default_model}, not a moving alias.")
    return provider, model


def _lock_file(handle: Any) -> None:
    """Lock without waiting. The lock ends when the file is closed or the run stops."""
    if os.name == "nt":
        import msvcrt

        # One byte far past the end, so other programs can still read the answers.
        handle.seek(0x7FFF0000)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


class AnswerStore:
    """Append-only JSONL file of answers, keyed by request hash."""

    def __init__(self, path: Optional[str | os.PathLike[str]] = None):
        self._path = Path(path) if path else None
        self._data: dict[str, dict] = {}
        self._failed: dict[str, str] = {}
        self._lock = threading.Lock()
        self._file: Any = None
        if self._path and self._path.exists():
            self._load()

    def _load(self) -> None:
        with self._path.open("r", encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    self._data.setdefault(row["key"], row["value"])
                except (ValueError, KeyError, TypeError) as exc:
                    raise DecisionModelError(
                        f"Saved answers file {self._path} is damaged at line {n}") from exc

    def open_for_writing(self) -> None:
        """Take sole write access, so two runs cannot save different answers."""
        with self._lock:
            if self._path is None or self._file is not None:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle = self._path.open("a", encoding="utf-8", newline="\n")
            try:
                _lock_file(handle)
            except OSError as exc:
                handle.close()
                raise DecisionModelError(
                    f"Another run is using {self._path}. Wait for it, or use another file.") from exc
            self._file = handle
            self._load()

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    def get(self, key: str) -> Optional[dict]:
        with self._lock:
            return self._data.get(key)

    def failure(self, key: str) -> Optional[str]:
        with self._lock:
            return self._failed.get(key)

    def fail(self, key: str, reason: str) -> Optional[dict]:
        """Note that a request failed. Returns the answer if one is already saved.

        The first outcome holds for the whole run, so two identical requests
        cannot end differently. Failures are not written to the file, so a new
        run tries again.
        """
        with self._lock:
            if key not in self._data:
                self._failed.setdefault(key, reason)
            return self._data.get(key)

    def put(self, key: str, value: dict) -> Optional[dict]:
        """Save and return the stored value, or None if this request already failed."""
        self.open_for_writing()
        with self._lock:
            if key in self._data:
                return self._data[key]
            if key in self._failed:
                return None
            self._data[key] = value
            if self._file is not None:
                self._file.write(json.dumps({"key": key, "value": value}, ensure_ascii=False,
                                            sort_keys=True) + "\n")
                self._file.flush()
            return value

    def __len__(self) -> int:
        return len(self._data)


def request_key(body: dict, sample: int = 0) -> str:
    raw = json.dumps({"body": body, "sample": sample}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


Transport = Callable[[str, dict, dict], tuple[int, Any]]


def _http_transport(url: str, headers: dict, body: dict) -> tuple[int, Any]:
    import httpx

    resp = httpx.post(url, headers=headers, json=body, timeout=60.0)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


class DecisionModel:
    """One pinned decision model, asked yes/no questions."""

    def __init__(self, spec: str, *, store: Optional[AnswerStore] = None, samples: int = 3,
                 offline: bool = False, transport: Optional[Transport] = None,
                 sleep: Callable[[float], None] = time.sleep):
        if samples < 1:
            raise ValueError("samples must be at least 1")
        self.provider, self.model = parse_model_spec(spec)
        self.samples = samples
        self.offline = offline
        self._store = store if store is not None else AnswerStore()
        self._transport = transport or _http_transport
        self._sleep = sleep
        self.usage = {"calls": 0, "input_tokens": 0, "reused": 0}
        self._usage_lock = threading.Lock()

    @property
    def id(self) -> str:
        return f"{self.provider.name}:{self.model}"

    def ask(self, state: dict, questions: dict[str, dict]) -> dict[str, list[float]]:
        """Return, for each question id, one yes-probability per sample."""
        body = {"model": self.model, "state": state, "questions": questions}
        body.update(dict(self.provider.extra_body))
        out: dict[str, list[float]] = {q: [] for q in questions}
        for sample in range(self.samples):
            key = request_key(body, sample)
            saved = self._store.get(key)
            if saved is None:
                saved = self._first_outcome(key, body, questions)
            else:
                self._count(reused=1)
            for q in questions:
                out[q].append(saved["answers"][q])
        return out

    def _first_outcome(self, key: str, body: dict, questions: dict[str, dict]) -> dict:
        saved = None
        if self._store.failure(key) is None:
            try:
                saved = self._store.put(key, self._call(body, questions))
            except DecisionModelError as exc:
                saved = self._store.fail(key, str(exc))
        if saved is None:
            raise DecisionModelError(self._store.failure(key) or f"{self.id} failed")
        return saved

    def _count(self, **kw: int) -> None:
        with self._usage_lock:
            for k, v in kw.items():
                self.usage[k] += v

    def _call(self, body: dict, questions: dict[str, dict]) -> dict:
        if self.offline:
            raise DecisionModelError(f"No saved answer from {self.id} for this request")
        api_key = os.environ.get(self.provider.key_env, "").strip()
        if not api_key:
            raise DecisionModelError(f"Set {self.provider.key_env} to use {self.id}")
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        last = "no attempt made"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                self._sleep(min(30.0, 2.0 ** (attempt - 1)))
            try:
                status, payload = self._transport(self.provider.url, headers, body)
            except Exception as exc:  # network errors differ per transport
                last = type(exc).__name__
                continue
            if status == 200:
                return self._validate(payload, questions)
            last = f"HTTP {status}"
            if status not in _RETRY_STATUS:
                break
        raise DecisionModelError(f"{self.id} failed: {last}")

    def _validate(self, payload: Any, questions: dict[str, dict]) -> dict:
        if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
            raise DecisionModelError(f"{self.id} returned an unreadable reply")
        served = payload.get("model")
        if served != self.model:
            raise DecisionModelError(f"Asked for {self.model} but {served!r} answered")
        answers: dict[str, float] = {}
        for q in questions:
            p = (payload["answers"].get(q) or {}).get("noul")
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0.0 <= p <= 1.0:
                raise DecisionModelError(f"{self.id} gave no valid answer to {q}")
            answers[q] = float(p)
        tokens = (payload.get("usage") or {}).get("input_tokens")
        self._count(calls=1, input_tokens=tokens if isinstance(tokens, int) else 0)
        return {"model": served, "answers": answers}
