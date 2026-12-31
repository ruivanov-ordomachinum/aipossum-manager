"""Короткие наборы на качество: GSM8K, MMLU-Pro, IFEval — подвыборки, проверка ответов без сторонних библиотек.

Датасеты берутся у Hugging Face (datasets-server, публичные) один раз и кладутся в кэш (<out>/datasets/*.jsonl);
дальше — без сети. Подвыборка детерминированная (одни и те же вопросы от прогона к прогону — иначе история несравнима).
IFEval: проверяются только промпты, все инструкции которых мы умеем проверять (см. CHECKS); сколько взято — в отчёте.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

ROWS_API = "https://datasets-server.huggingface.co/rows"
DATASETS = {   # имя → (dataset, config, split, offsets страниц по 100 — разнесены, чтобы захватить все разделы)
    "gsm8k": ("openai/gsm8k", "main", "test", [0, 400, 800, 1200]),
    "mmlu_pro": ("TIGER-Lab/MMLU-Pro", "default", "test", [i * 1200 for i in range(10)]),
    "ifeval": ("google/IFEval", "default", "train", [0, 100, 200, 300, 400, 500]),
}


# Запасной источник, если datasets-server лежит: тот же набор в исходном репозитории, тот же порядок строк
# (у HF test split GSM8K — это он же), поэтому подвыборка та же и история сравнима.
FALLBACK = {
    "gsm8k": "https://raw.githubusercontent.com/openai/grade-school-math/master/grade_school_math/data/test.jsonl",
}
RETRIES = 4                      # datasets-server нередко отвечает 502/503/429 на одну страницу — это не повод ронять тест
_sleep = time.sleep


def _page(url: str, timeout: int, name: str) -> list[dict]:
    for i in range(RETRIES):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:   # noqa: S310 — фиксированный https URL
                return [x["row"] for x in json.load(r)["rows"]]
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == RETRIES - 1:
                raise RuntimeError(f"датасет {name}: Hugging Face datasets-server ответил {e.code} — "
                                   f"повторите позже (кэш появится после первой удачной загрузки)") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if i == RETRIES - 1:
                raise RuntimeError(f"датасет {name}: нет доступа к datasets-server.huggingface.co ({e})") from e
        _sleep(2 ** (i + 1))
    raise AssertionError("unreachable")


def load(name: str, cache_dir: str, timeout: int = 60) -> list[dict]:
    path = os.path.join(cache_dir, f"{name}.jsonl")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    ds, cfg, split, offsets = DATASETS[name]
    rows: list[dict] = []
    try:
        for off in offsets:
            q = urllib.parse.urlencode({"dataset": ds, "config": cfg, "split": split, "offset": off, "length": 100})
            rows += _page(f"{ROWS_API}?{q}", timeout, name)
    except RuntimeError:
        if name not in FALLBACK:
            raise
        with urllib.request.urlopen(FALLBACK[name], timeout=timeout) as r:   # noqa: S310 — фиксированный https URL
            allrows = [json.loads(x) for x in r.read().decode().splitlines() if x.strip()]
        rows = [x for off in offsets for x in allrows[off:off + 100]]
    os.makedirs(cache_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
    os.replace(tmp, path)
    return rows


def pick(rows: list, n: int) -> list:
    """Каждая k-я строка — детерминированно и равномерно по разделам."""
    if n >= len(rows):
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)]


# ── GSM8K ────────────────────────────────────────────────────────────────
GSM8K_PROMPT = ("Solve the math problem. Think step by step briefly, then give the final answer on the last line "
                "as 'Answer: <number>'.\n\nProblem: {q}")
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _norm_num(s: str) -> str | None:
    s = s.replace(",", "").replace("$", "").strip().rstrip(".")
    try:
        v = float(s)
    except ValueError:
        return None
    return str(int(v)) if v == int(v) else str(v)


def gsm8k_gold(answer: str) -> str | None:
    return _norm_num(answer.split("####")[-1])


def gsm8k_pred(text: str) -> str | None:
    m = re.findall(r"answer\s*[:：]?\s*\**\s*\$?(-?[\d,]+(?:\.\d+)?)", text, re.I)
    if m:
        return _norm_num(m[-1])
    nums = _NUM.findall(text)
    return _norm_num(nums[-1]) if nums else None


# ── MMLU-Pro ─────────────────────────────────────────────────────────────
LETTERS = "ABCDEFGHIJ"


def mmlu_prompt(row: dict) -> str:
    opts = "\n".join(f"{LETTERS[i]}. {o}" for i, o in enumerate(row["options"]))
    return (f"The following is a multiple choice question about {row.get('category', 'general knowledge')}. "
            f"Think briefly, then finish with 'The answer is (X)' where X is the letter.\n\n"
            f"Question: {row['question']}\nOptions:\n{opts}")


def mmlu_pred(text: str) -> str | None:
    for pat in (r"answer is\s*\(?([A-J])\)?", r"[Aa]nswer\s*[:：]\s*\(?([A-J])\)?", r"\(([A-J])\)\s*$"):
        m = re.findall(pat, text)
        if m:
            return m[-1]
    m = re.findall(r"\b([A-J])\b", text[-40:])
    return m[-1] if m else None


# ── IFEval (подмножество проверяемых инструкций) ──────────────────────────
def _cmp(n: float, relation: str, target: float) -> bool:
    return n < target if relation == "less than" else n >= target


def _words(t: str) -> list[str]:
    return re.findall(r"\b\w+\b", t)


def _sentences(t: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", t.strip()) if s.strip()])


CHECKS = {
    "punctuation:no_comma": lambda t, k: "," not in t,
    "change_case:english_lowercase": lambda t, k: t == t.lower() and any(c.isalpha() for c in t),
    "change_case:english_capital": lambda t, k: t == t.upper() and any(c.isalpha() for c in t),
    "change_case:capital_word_frequency": lambda t, k: _cmp(len([w for w in _words(t) if w.isupper() and len(w) > 1]),
                                                             k["capital_relation"], k["capital_frequency"]),
    "detectable_format:number_bullet_lists": lambda t, k: len(re.findall(r"^\s*[*-]\s", t, re.M)) == k["num_bullets"],
    "detectable_format:title": lambda t, k: bool(re.search(r"<<[^\n]+>>", t)),
    "detectable_format:json_format": lambda t, k: _is_json(t),
    "detectable_format:number_highlighted_sections": lambda t, k: len(re.findall(r"\*[^\n*]+\*", t)) >= k["num_highlights"],
    "detectable_format:multiple_sections": lambda t, k: len(re.split(rf"\s?{re.escape(k['section_spliter'])}\s?\d+\s?", t)) - 1
    >= k["num_sections"],
    "length_constraints:number_words": lambda t, k: _cmp(len(_words(t)), k["relation"], k["num_words"]),
    "length_constraints:number_sentences": lambda t, k: _cmp(_sentences(t), k["relation"], k["num_sentences"]),
    "length_constraints:number_paragraphs": lambda t, k: len([p for p in re.split(r"\s?\*\*\*\s?", t) if p.strip()])
    == k["num_paragraphs"],
    "keywords:existence": lambda t, k: all(re.search(rf"\b{re.escape(w)}\b", t, re.I) for w in k["keywords"]),
    "keywords:forbidden_words": lambda t, k: not any(re.search(rf"\b{re.escape(w)}\b", t, re.I) for w in k["forbidden_words"]),
    "keywords:frequency": lambda t, k: _cmp(len(re.findall(rf"\b{re.escape(k['keyword'])}\b", t, re.I)),
                                            k["relation"], k["frequency"]),
    "keywords:letter_frequency": lambda t, k: _cmp(t.lower().count(k["letter"].lower()), k["let_relation"], k["let_frequency"]),
    "startend:end_checker": lambda t, k: t.strip().strip('"').lower().endswith(k["end_phrase"].strip().lower()),
    "startend:quotation": lambda t, k: len(t.strip()) > 1 and t.strip()[0] == '"' and t.strip()[-1] == '"',
    "detectable_content:postscript": lambda t, k: bool(re.search(rf"^\s*{re.escape(k['postscript_marker'])}", t, re.M | re.I)),
    "detectable_content:number_placeholders": lambda t, k: len(re.findall(r"\[[^\]]+\]", t)) >= k["num_placeholders"],
    "combination:repeat_prompt": lambda t, k: t.strip().lower().startswith(k["prompt_to_repeat"].strip().lower()),
    "combination:two_responses": lambda t, k: len([p for p in t.split("******") if p.strip()]) == 2,
}


def _is_json(t: str) -> bool:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t.strip(), flags=re.I)
    try:
        json.loads(t)
        return True
    except ValueError:
        return False


def ifeval_supported(row: dict) -> bool:
    return all(i in CHECKS for i in row["instruction_id_list"])


def ifeval_check(row: dict, text: str) -> dict[str, bool]:
    out = {}
    for iid, kw in zip(row["instruction_id_list"], row["kwargs"], strict=False):
        kw = {k: v for k, v in (kw or {}).items() if v is not None}
        try:
            out[iid] = bool(CHECKS[iid](text, kw))
        except (KeyError, TypeError, re.error):
            out[iid] = False
    return out
