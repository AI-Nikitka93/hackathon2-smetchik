"""Independent local F1 & mark_acc evaluator matching the competition rules."""
from __future__ import annotations

from difflib import SequenceMatcher
import math
import re
from typing import Any

import numpy as np
from scipy.optimize import linear_sum_assignment


def _norm_unit_for_score(u: str) -> str:
    s = (u or "").strip().lower()
    s = s.replace("²", "2").replace("³", "3").replace(" ", "").rstrip(".")
    return s


def _norm_qty_for_score(q: Any) -> float | None:
    if q is None or isinstance(q, bool):
        return None
    if isinstance(q, (int, float)):
        val = float(q)
        return val if math.isfinite(val) else None
    s = str(q).strip().replace(" ", "").replace(",", ".")
    try:
        val = float(s)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _tokenize(text: str) -> list[str]:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[^a-zа-я0-9]+", " ", t)
    return sorted(tok for tok in t.split() if tok)


def name_similarity(a: str, b: str) -> float:
    """Order- and punctuation-insensitive token + character overlap similarity."""
    ta = _tokenize(a)
    tb = _tokenize(b)
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    sa = " ".join(ta)
    sb = " ".join(tb)
    if sa == sb:
        return 1.0
    # Token Jaccard + SequenceMatcher ratio
    set_a, set_b = set(ta), set(tb)
    jacc = len(set_a & set_b) / float(len(set_a | set_b))
    seq = SequenceMatcher(None, sa, sb).ratio()
    return 0.5 * jacc + 0.5 * seq


def _norm_mark(m: str) -> str:
    s = (m or "").lower().replace("ё", "е")
    s = re.sub(r"[^a-zа-я0-9]+", "", s)
    return s


def evaluate_section(
    pred: list[dict[str, Any]],
    etalon: list[dict[str, Any]],
    match_page: bool = True,
    sim_threshold: float = 0.60,
    is_materials: bool = False,
) -> dict[str, Any]:
    n_p = len(pred)
    n_e = len(etalon)
    if n_p == 0 and n_e == 0:
        return {"f1": 1.0, "precision": 1.0, "recall": 1.0, "rows": 0, "etalon_rows": 0, "matched": 0}
    if n_p == 0 or n_e == 0:
        return {"f1": 0.0, "precision": 0.0, "recall": 0.0, "rows": n_p, "etalon_rows": n_e, "matched": 0}

    # Maximum bipartite matching via Hungarian algorithm on compatible pairs
    sim_mat = np.full((n_p, n_e), -1.0, dtype=np.float64)
    for i, p in enumerate(pred):
        pu = _norm_unit_for_score(p.get("unit", ""))
        pq = _norm_qty_for_score(p.get("qty"))
        pp = p.get("page")
        for j, e in enumerate(etalon):
            if match_page and pp != e.get("page"):
                continue
            eu = _norm_unit_for_score(e.get("unit", ""))
            eq = _norm_qty_for_score(e.get("qty"))
            if pu != eu or pq is None or eq is None or abs(pq - eq) > 1e-6:
                continue
            sim = name_similarity(p.get("name", ""), e.get("name", ""))
            if sim >= sim_threshold:
                sim_mat[i, j] = sim

    # Weight match existence heavily (+10.0) so we maximize cardinality first, then similarity
    cost = np.where(sim_mat >= 0, -(10.0 + sim_mat), 0.0)
    row_ind, col_ind = linear_sum_assignment(cost)
    matched_pairs = [(i, j) for i, j in zip(row_ind, col_ind) if sim_mat[i, j] >= 0]
    matched = len(matched_pairs)

    precision = matched / float(n_p)
    recall = matched / float(n_e)
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    out: dict[str, Any] = {
        "f1": round(f1, 4),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "rows": n_p,
        "etalon_rows": n_e,
        "matched": matched,
    }
    if is_materials:
        mark_ok = 0
        for i, j in matched_pairs:
            if _norm_mark(pred[i].get("mark", "")) == _norm_mark(etalon[j].get("mark", "")):
                mark_ok += 1
        out["mark_acc"] = round(mark_ok / float(matched), 4) if matched > 0 else 0.0
    return out


def evaluate_answer(
    pred: dict[str, Any],
    etalon: dict[str, Any],
    match_page: bool = True,
    sim_threshold: float = 0.60,
) -> dict[str, Any]:
    mat = evaluate_section(
        pred.get("materials", []),
        etalon.get("materials", []),
        match_page=match_page,
        sim_threshold=sim_threshold,
        is_materials=True,
    )
    wrk = evaluate_section(
        pred.get("works", []),
        etalon.get("works", []),
        match_page=match_page,
        sim_threshold=sim_threshold,
        is_materials=False,
    )
    score = 0.5 * (mat["f1"] + wrk["f1"])
    return {
        "materials": {k: v for k, v in mat.items() if k != "mark_acc"},
        "mark_acc": mat.get("mark_acc", 0.0),
        "works": wrk,
        "score": round(score, 4),
    }
