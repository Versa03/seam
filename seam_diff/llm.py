"""Chat client for strategy synthesis and eval refactor generation (docs/CONTRACTS.md section 11).

Stdlib only. The key comes from FIREWORKS_API_KEY and never appears in errors, logs or receipts.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence

FIREWORKS_URL = "https://api.fireworks.ai/inference/v1/chat/completions"
KEY_ENV = "FIREWORKS_API_KEY"
_RETRY_CODES = frozenset({408, 429, 500, 502, 503, 504})


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class Reply:
    text: str
    model: str  # the model id the server reports, else the requested id
    latency_s: float


class ChatClient(Protocol):
    model: str

    def chat(self, messages: Sequence[dict], *, max_tokens: int = 1024, temperature: float = 0.0,
             timeout_s: float = 60.0, reasoning_effort: str | None = None) -> Reply: ...


class FireworksClient:
    def __init__(self, api_key: str, model: str, *, url: str = FIREWORKS_URL, retries: int = 2) -> None:
        self._key = api_key
        self.model = model
        self.url = url
        self.retries = retries

    def __repr__(self) -> str:
        return f"FireworksClient(model={self.model!r})"

    def chat(self, messages: Sequence[dict], *, max_tokens: int = 1024, temperature: float = 0.0,
             timeout_s: float = 60.0, reasoning_effort: str | None = None) -> Reply:
        payload = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        try:
            return self._post(payload, timeout_s)
        except LLMError as exc:
            if reasoning_effort is None or not str(exc).startswith("HTTP 400"):
                raise
            del payload["reasoning_effort"]  # some routed models reject the field
            return self._post(payload, timeout_s)

    def _post(self, payload: dict, timeout_s: float) -> Reply:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
                   "Accept": "application/json"}
        started = time.perf_counter()
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=timeout_s) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code in _RETRY_CODES and attempt < self.retries:
                    time.sleep(2 ** attempt)
                    continue
                snippet = exc.read()[:300].decode("utf-8", "replace")
                raise LLMError(f"HTTP {exc.code}: {snippet}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError(f"request failed: {type(exc).__name__}: {exc}") from None
        try:
            text = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise LLMError("response has no choices[0].message") from None
        return Reply(text=text, model=str(data.get("model") or self.model),
                     latency_s=time.perf_counter() - started)


@dataclass
class FakeClient:
    """Test double. `replies` is a list consumed in order, or a function of the messages."""

    replies: list[str] | Callable[[Sequence[dict]], str]
    model: str = "fake-model"
    latency_s: float = 0.0
    calls: list[list[dict]] = field(default_factory=list)
    efforts: list[str | None] = field(default_factory=list)

    def chat(self, messages: Sequence[dict], *, max_tokens: int = 1024, temperature: float = 0.0,
             timeout_s: float = 60.0, reasoning_effort: str | None = None) -> Reply:
        self.calls.append([dict(m) for m in messages])
        self.efforts.append(reasoning_effort)
        if callable(self.replies):
            text = self.replies(messages)
        else:
            if not self.replies:
                raise LLMError("FakeClient has no replies left")
            text = self.replies.pop(0)
        return Reply(text=text, model=self.model, latency_s=self.latency_s)


def has_key() -> bool:
    return bool(os.environ.get(KEY_ENV))


def client_from_env(model: str) -> FireworksClient | None:
    key = os.environ.get(KEY_ENV)
    return FireworksClient(key, model) if key else None
