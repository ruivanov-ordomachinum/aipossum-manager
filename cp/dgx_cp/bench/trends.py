"""Показатели прогона и их ход во времени: что вынуть из результата и не стала ли модель хуже, чем обычно."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from statistics import fmean, median

# Версия набора тестов. Задания и способ счёта поменялись — номер растёт, и прогоны разных версий между собой не
# сравниваются. 1 — до v0.4.0 (в контексте прогона номера нет), 2 — свой набор (client/tasks/sandbox/suite).
SUITE = 2


def _avg(values) -> float | None:
    good = [v for v in values if isinstance(v, int | float) and math.isfinite(v)]
    return fmean(good) if good else None


def _share(part: float, whole: float) -> float | None:
    return 100 * part / whole if whole else None


def _speeds(kind: str, temperature: float, field: str = "tps") -> Callable[[list], float | None]:
    return lambda rows: _avg(r.get(field) for r in rows if (r["kind"], r["temperature"]) == (kind, temperature))


def _graded(rows: list[dict]) -> float | None:
    fair = [r for r in rows if r.get("problem") not in ("cut_off", "sandbox")]
    return _share(sum(r["passed"] for r in fair), sum(r["total"] for r in fair))


def _correct(res: dict) -> float | None:
    return _share(res["correct"], res["total"])


@dataclass(frozen=True)
class Metric:
    label: str
    unit: str
    test: str                            # из какого теста
    read: Callable                       # как получить из его результата
    higher: bool = True
    dataset: bool = False                # открытый набор с прежним счётом: сравним и между версиями SUITE

    @property
    def points(self) -> bool:
        return self.unit == "%"


METRICS = {
    "decode_code": Metric("Decode, code", "t/s", "decode", _speeds("code", 0.0)),
    "decode_prose": Metric("Decode, prose", "t/s", "decode", _speeds("prose", 0.7)),
    "decode_complex": Metric("Decode, complex code", "t/s", "complex", lambda rows: _avg(r.get("tps") for r in rows)),
    "accept_len": Metric("Tokens per step with the draft", "", "decode", _speeds("code", 0.0, "accept_len")),
    "conc_total": Metric("Total speed, parallel requests", "t/s", "conc", lambda r: r.get("total_tps")),
    "prefill_tps": Metric("Prefill", "t/s", "prefill", lambda rows: _avg(r.get("prefill_tps") for r in rows)),
    "ttft_s": Metric("First token after a long prompt", "s", "prefill", lambda rows: _avg(r.get("first_s") for r in rows),
                     higher=False),
    "stall_ms": Metric("Longest pause beside a long prompt", "ms", "stall",
                       lambda rows: max((r["worst_ms"] for r in rows if r.get("worst_ms") is not None), default=None),
                       higher=False),
    "tools_pct": Metric("Right tool and arguments", "%", "tools", _correct),
    "needle_pct": Metric("Phrase found in a long document", "%", "needle",
                         lambda rows: _share(sum(bool(r["found"]) for r in rows), len(rows))),
    "complex_pct": Metric("Complex code, checks passed", "%", "complex", _graded),
    "curve_peak": Metric("Peak total speed on the load curve", "t/s", "curve",
                         lambda rows: max((r["total_tps"] for r in rows), default=None)),
    "gsm8k_pct": Metric("GSM8K (math)", "%", "gsm8k", _correct, dataset=True),
    "mmlu_pro_pct": Metric("MMLU-Pro (knowledge)", "%", "mmlu_pro", _correct, dataset=True),
    "ifeval_pct": Metric("IFEval (following instructions)", "%", "ifeval", _correct, dataset=True),
}

CONTEXT = {"image": "image", "image_id": "image build", "engine": "engine", "quantization": "quantization",
           "kv_cache_dtype": "KV cache type", "max_context": "context", "draft_method": "draft method",
           "speculative_tokens": "draft tokens", "think_tokens": "reasoning budget"}
COMPARE_WITH = 5                         # «обычно» — медиана стольких прежних прогонов, где показатель есть
TOLERANCE = {"t/s": 7.0, "": 7.0, "s": 20.0, "ms": 20.0, "%": 8.0}   # % от обычного; для долей — процентные пункты
NOISE = 3.0                              # у «шумного» показателя допуск шире: столько медианных отклонений


def extract(result: dict) -> dict[str, float]:
    """Показатели, которые есть в результате: упавший, пропущенный или не запускавшийся тест не даёт ничего."""
    out = {}
    for key, m in METRICS.items():
        part = result.get(m.test)
        if not part or (isinstance(part, dict) and ("error" in part or "skipped" in part)):
            continue
        value = m.read(part)
        if value is not None and math.isfinite(value):
            out[key] = round(value, 2 if m.unit in ("", "s") else 1)
    return out


def suite_of(run: dict) -> int:
    return (run.get("context") or {}).get("suite", 1)


def comparable(key: str, a: dict, b: dict) -> bool:
    """Можно ли сравнивать показатель key двух прогонов."""
    return suite_of(a) == suite_of(b) or (key in METRICS and METRICS[key].dataset)


def differences(old: dict | None, new: dict | None) -> list[str]:
    """Чем отличались условия двух прогонов: `image: vllm:0.29 → vllm:0.30`."""
    old, new = old or {}, new or {}
    return [f"{label}: {old[k]} → {new[k]}" for k, label in CONTEXT.items()
            if None not in (old.get(k), new.get(k)) and old[k] != new[k]]


def regressions(runs: list[dict]) -> list[dict]:
    """Что в последнем прогоне заметно хуже обычного. runs — удачные прогоны модели от старых к новым."""
    if not runs:
        return []
    *before, last = runs
    found = []
    for key, m in METRICS.items():
        past = [r for r in before if key in r["metrics"] and comparable(key, r, last)][-COMPARE_WITH:]
        if key not in last["metrics"] or not past:
            continue
        now, values = last["metrics"][key], [r["metrics"][key] for r in past]
        usual = median(values)
        scale = 1.0 if m.points else abs(usual) / 100
        if not scale:
            continue
        spread = median(abs(v - usual) for v in values) / scale
        change = (now - usual) / scale
        worse = -change if m.higher else change
        if worse > max(TOLERANCE[m.unit], NOISE * spread):
            found.append({"metric": key, "label": m.label, "unit": m.unit, "now": now, "usual": round(usual, 2),
                          "change": round(change, 1), "points": m.points,
                          "since": differences(past[-1].get("context"), last.get("context"))})
    return found
