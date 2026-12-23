"""Frozen result-set scorer. Column names and column order are ignored, the
column count must match, row order counts only when the question asks for it."""
from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal
from itertools import permutations

ABS_TOL, REL_TOL = 0.01, 1e-6


def _norm(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dt.datetime) and v.time() == dt.time(0):
        return v.date()
    return v


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, abs_tol=ABS_TOL, rel_tol=REL_TOL)
    return a == b


def _row_eq(x, y) -> bool:
    return all(map(_same, x, y))


def results_match(gold: list[tuple], pred: list[tuple], n_gold_cols: int,
                  n_pred_cols: int, ordered: bool) -> bool:
    if n_gold_cols != n_pred_cols or len(gold) != len(pred):
        return False
    gold = [tuple(map(_norm, r)) for r in gold]
    pred = [tuple(map(_norm, r)) for r in pred]
    for perm in permutations(range(n_gold_cols)):
        rows = [tuple(r[i] for i in perm) for r in pred]
        if ordered:
            if all(map(_row_eq, gold, rows)):
                return True
            continue
        left = list(rows)
        for g in gold:
            hit = next((i for i, r in enumerate(left) if _row_eq(g, r)), None)
            if hit is None:
                break
            left.pop(hit)
        else:
            return True
    return False


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p, d = k / n, 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, mid - half), min(1.0, mid + half))
