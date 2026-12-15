#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.classifier import classify_fallback

EVAL_FILE = ROOT / "tests" / "eval_cases.json"


def run_eval(eval_path: Path = EVAL_FILE) -> dict[str, float | int]:
    cases = json.loads(eval_path.read_text(encoding="utf-8"))
    total = len(cases)
    cat_ok = 0
    prio_ok = 0
    both_ok = 0

    by_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    by_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    mismatches: list[str] = []

    for case in cases:
        res = classify_fallback(case["message"])
        exp_cat = case["expected_category"]
        exp_prio = case["expected_priority"]
        lang = case["lang"]

        c_match = res.category == exp_cat
        p_match = res.priority == exp_prio
        b_match = c_match and p_match

        cat_ok += int(c_match)
        prio_ok += int(p_match)
        both_ok += int(b_match)

        for bucket in (by_lang[lang], by_cat[exp_cat]):
            bucket[0] += 1
            bucket[1] += int(c_match)
            bucket[2] += int(p_match)
            bucket[3] += int(b_match)

        if not b_match:
            mismatches.append(
                f"  - [{case['id']}] expected=({exp_cat}, {exp_prio}) "
                f"got=({res.category}, {res.priority}) :: {case['message']}"
            )

    print(f"Fallback Classifier Evaluation ({total} RU+EN tickets)")
    print("=" * 64)
    print(f"{'Slice':<14} {'Total':>6} {'Category':>14} {'Priority':>14} {'Exact':>14}")
    print("-" * 64)

    def _row(label: str, n: int, c: int, p: int, b: int) -> str:
        return (
            f"{label:<14} {n:>6} "
            f"{c:>3}/{n:<2} ({100 * c / n:5.1f}%) "
            f"{p:>3}/{n:<2} ({100 * p / n:5.1f}%) "
            f"{b:>3}/{n:<2} ({100 * b / n:5.1f}%)"
        )

    print(_row("OVERALL", total, cat_ok, prio_ok, both_ok))
    print("-" * 64)
    for lang in sorted(by_lang):
        n, c, p, b = by_lang[lang]
        print(_row(f"lang={lang}", n, c, p, b))
    print("-" * 64)
    for cat in ("payment", "dns", "bug", "account", "other"):
        if cat in by_cat:
            n, c, p, b = by_cat[cat]
            print(_row(f"cat={cat}", n, c, p, b))
    print("=" * 64)

    if mismatches:
        print("Mismatches:")
        for line in mismatches:
            print(line)
    else:
        print("Mismatches: none")

    return {
        "total": total,
        "category_accuracy": cat_ok / total if total else 0.0,
        "priority_accuracy": prio_ok / total if total else 0.0,
        "exact_accuracy": both_ok / total if total else 0.0,
    }


if __name__ == "__main__":
    run_eval()
