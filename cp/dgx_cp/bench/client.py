"""Клиент движка для бенчмарка: ответы потоком с отметками времени и счётчики из /metrics (vLLM и llama-server)."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

SAMPLE = re.compile(r"^(?:vllm|llamacpp):(\w+?)(?:_total)?(?:\{.*\})?\s+([-+.\deE]+|NaN)$")
ACTIVE = {"num_requests_running", "num_requests_waiting", "requests_processing", "requests_deferred"}
SPECULATION = {"spec_decode_num_drafts": "rounds", "spec_decode_num_draft_tokens": "proposed",
               "spec_decode_num_accepted_tokens": "accepted"}


@dataclass
class Counters:
    """Срез /metrics: active — сколько запросов в движке (None — он этого не сообщает), остальное — работа черновика."""

    active: float | None = None
    rounds: float = 0
    proposed: float = 0
    accepted: float = 0


@dataclass
class Answer:
    text: str
    tokens: int
    prompt_tokens: int
    first_s: float                       # до первого токена (рассуждения тоже считаются)
    total_s: float
    cut: bool                            # упёрся в max_tokens
    proposed: int = 0                    # llama-server сообщает о черновике в самом ответе
    accepted: int = 0
    arrivals: list[float] = field(default_factory=list, repr=False)

    @property
    def tps(self) -> float | None:
        """Скорость генерации без ожидания первого токена."""
        span = self.total_s - self.first_s
        return (self.tokens - 1) / span if self.tokens > 1 and span > 0 else None


class EngineClient:
    def __init__(self, base: str, model: str = ""):
        self.base = base.rstrip("/")
        self.model = model
        self._mine, self._lock = 0, threading.Lock()

    @property
    def mine(self) -> int:
        """Сколько запросов в движке сейчас наших."""
        with self._lock:
            return self._mine

    def _count(self, d: int) -> None:
        with self._lock:
            self._mine += d

    def _open(self, path: str, body: dict | None = None, timeout: float = 900):
        req = urllib.request.Request(self.base + path, method="POST" if body else "GET",  # noqa: S310 — адрес движка от CP
                                     data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310

    def card(self, timeout: float = 15) -> dict:
        with self._open("/v1/models", timeout=timeout) as r:
            return json.load(r)["data"][0]

    def alive(self) -> bool:
        try:
            self.card(timeout=10)
            return True
        except Exception:
            return False

    def counters(self) -> Counters:
        c = Counters()
        try:
            with self._open("/metrics", timeout=5) as r:
                text = r.read().decode(errors="replace")
        except OSError:
            return c
        for name, value in filter(None, (m and m.groups() for m in map(SAMPLE.match, text.splitlines()))):
            if name in ACTIVE:
                c.active = (c.active or 0) + float(value)
            elif name in SPECULATION:
                key = SPECULATION[name]
                setattr(c, key, getattr(c, key) + float(value))
        return c

    def ask(self, prompt: str, limit: int, *, temperature: float | None = None, think: bool | None = None,
            on_token: Callable[[float], None] | None = None) -> Answer:
        body: dict = {"model": self.model, "messages": [{"role": "user", "content": prompt}], "max_tokens": limit,
                      "stream": True, "stream_options": {"include_usage": True}}
        if temperature is not None:
            body["temperature"] = temperature
        if think is not None:
            body["chat_template_kwargs"] = {"enable_thinking": think}
        text, arrivals, usage, draft, reason = [], [], {}, {}, None
        self._count(1)
        try:
            began = time.perf_counter()
            with self._open("/v1/chat/completions", body) as r:
                for event in self._events(r):
                    usage = event.get("usage") or usage
                    draft = event.get("timings") or draft
                    for choice in event.get("choices") or ():
                        reason = choice.get("finish_reason") or reason
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text.append(delta["content"])
                        elif not (delta.get("reasoning_content") or delta.get("reasoning")):
                            continue
                        arrivals.append(time.perf_counter())
                        if on_token:
                            on_token(arrivals[-1])
            ended = time.perf_counter()
        finally:
            self._count(-1)
        if "completion_tokens" not in usage:
            raise RuntimeError("the engine closed the stream without token usage")
        return Answer("".join(text), usage["completion_tokens"], usage.get("prompt_tokens", 0),
                      (arrivals[0] if arrivals else ended) - began, ended - began, reason == "length",
                      draft.get("draft_n") or 0, draft.get("draft_n_accepted") or 0, arrivals)

    @staticmethod
    def _events(lines):
        for raw in lines:
            head, _, data = raw.decode("utf-8", "replace").partition(":")
            data = data.strip()
            if head == "data" and data and data != "[DONE]":
                yield json.loads(data)

    def tool_choice(self, prompt: str, tools: list[dict], limit: int, temperature: float) -> dict:
        """Ответ модели на запрос с инструментами: message из единственного choice."""
        self._count(1)
        try:
            with self._open("/v1/chat/completions", {
                    "model": self.model, "messages": [{"role": "user", "content": prompt}], "tools": tools,
                    "tool_choice": "auto", "max_tokens": limit, "temperature": temperature}) as r:
                return json.load(r)["choices"][0]["message"]
        finally:
            self._count(-1)


def speculation(before: Counters, after: Counters, answers: list[Answer]) -> dict:
    """Работа черновика за группу ответов: accept_len — токенов на один шаг основной модели, accept_rate — доля принятых
    из предложенных. vLLM считает шаги сам; у llama-server каждый шаг даёт один свой токен сверх принятых."""
    rounds, accepted = after.rounds - before.rounds, after.accepted - before.accepted
    proposed = after.proposed - before.proposed
    if rounds > 0:
        length = 1 + accepted / rounds
    else:
        proposed, accepted = sum(a.proposed for a in answers), sum(a.accepted for a in answers)
        steps = sum(a.tokens for a in answers) - accepted
        if not proposed or steps <= 0:
            return {}
        length = 1 + accepted / steps
    return {"accept_len": round(length, 2), **({"accept_rate": round(accepted / proposed, 3)} if proposed > 0 else {})}
