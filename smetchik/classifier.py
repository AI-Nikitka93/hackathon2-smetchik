"""General GOST/SPDS table classification (materials / works / ignore)."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class TableClassification:
    kind: str  # "materials", "works", or "ignore"
    reason: str
    header_rows: int  # number of header rows at the top of the table (0, 1, or 2)


_NEGATIVE_PATTERNS = [
    r"ведомост\w*\s+рабоч\w*\s+чертеж",
    r"ведомост\w*\s+ссылочн",
    r"ведомост\w*\s+основн\w*\s+комплект",
    r"кабельн\w*\s+журнал",
    r"экспликац",
    r"условн\w*\s+обозначен",
    r"общи\w*\s+данны",
    r"общи\w*\s+указани",
]

_TITLE_BLOCK_STOP_PATTERNS = [
    r"\bизм\.?\b",
    r"\bкол\.?\s*уч\b",
    r"\bподп\.?\b",
    r"\bстади[яи]\b",
    r"\bлистов\b",
    r"\bн\.?\s*контр",
    r"\bпроверил\b",
    r"\bразработ",
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("ё", "е")).strip()


def is_title_block_row(row_texts: list[str]) -> bool:
    """Detect whether a table row has wandered into a GOST title block (штамп)."""
    joined = _norm(" ".join(row_texts))
    if not joined:
        return False
    hits = sum(1 for pat in _TITLE_BLOCK_STOP_PATTERNS if re.search(pat, joined))
    if hits >= 2:
        return True
    # Also detect a row whose cells contain "лист" + "листов" or "стадия" + "лист"
    if re.search(r"\bлист\b", joined) and re.search(r"\bлистов\b", joined):
        return True
    return False


def is_column_number_row(row_texts: list[str]) -> bool:
    """Detect GOST Specification column-numbering row like ['1', '2', '3', '4', '5', ...]."""
    non_empty = [t.strip() for t in row_texts if t.strip()]
    if len(non_empty) < 4:
        return False
    # All non-empty cells should be single small integers (1..12)
    ints = []
    for t in non_empty:
        cleaned = re.sub(r"[^0-9]", "", t)
        if not cleaned or len(t.strip()) > 2:
            return False
        ints.append(int(cleaned))
    if len(ints) < 4:
        return False
    # Should be monotonically increasing small column numbers
    increasing = sum(1 for a, b in zip(ints, ints[1:]) if 0 < b - a <= 2)
    return increasing >= len(ints) - 2 and min(ints) <= 3 and max(ints) <= 15


def _has_header_keywords(row_texts: list[str]) -> bool:
    kws = (
        "наименов",
        "ед.",
        "единиц",
        "измер",
        "количеств",
        "коли-",
        "поз",
        "тип,",
        "марка",
        "обознач",
        "поставщ",
        "прим",
        "масса",
        "код",
        "п.п",
        "п/п",
        "n/n",
        "n.n",
        "non",
        "nn",
        "изм",
        "u3m",
        "объем",
        "вид работ",
        "вид работы",
        "виды работ",
        "обоснов",
        "шифр",
        "расценк",
        "стоимост",
        "пикет",
        "площад",
    )
    kol_re = re.compile(r"(?<![а-яёa-z])кол(?:-?[вб]о|\.)(?![а-яёa-z])")
    pk_plus_re = re.compile(r"(?<![а-яёa-z])пк\+(?![а-яёa-z0-9])")
    joined = _norm(" ".join(row_texts))
    hits = sum(1 for kw in kws if kw in joined)
    if kol_re.search(joined):
        hits += 1
    if pk_plus_re.search(joined) or any(_norm(c) == "пк" for c in row_texts):
        hits += 1
    if hits < 2:
        return False
    # Never classify a numbered data row (e.g. "1.2 | Щиток, марка ... | шт | 1 | поз. по схеме") as a header
    non_empty = [t.strip() for t in row_texts if t.strip()]
    if (
        len(non_empty) >= 3
        and re.fullmatch(r"\d+(?:\.\d+)*[а-яёa-z]?[.)]?", non_empty[0], flags=re.IGNORECASE)
        and any(re.fullmatch(r"\d+(?:[.,]\d+)?(?:/\d+(?:[.,]\d+)?)?", c) for c in non_empty[1:])
    ):
        return False
    cell_hits = 0
    for cell in row_texts:
        cn = _norm(cell)
        if cn and (any(kw in cn for kw in kws) or kol_re.search(cn) or pk_plus_re.search(cn) or cn == "пк"):
            cell_hits += 1
    return cell_hits >= 2


def count_header_rows(rows_texts: list[list[str]]) -> int:
    """Determine how many top rows are table header / column-number rows."""
    n = 0
    max_check = min(3, len(rows_texts))
    for i in range(max_check):
        if _has_header_keywords(rows_texts[i]) or is_column_number_row(rows_texts[i]):
            n = i + 1
        elif n > 0:
            break
    return n


def classify_table(
    header_texts: list[list[str]],
    title_block_text: str,
    n_cols: int,
    col_widths_ratio: list[float],
    prev_kind: str | None = None,
    prev_n_cols: int | None = None,
    prev_widths_ratio: list[float] | None = None,
    caption_text: str = "",
) -> TableClassification:
    """Classify a detected table into 'materials', 'works', or 'ignore'."""
    h_rows = count_header_rows(header_texts)
    header_joined = _norm(" ".join(" ".join(r) for r in header_texts[:h_rows]))
    tb_norm = _norm(f"{title_block_text} {caption_text}")

    # Check negative filters on title block / caption (never on data rows)
    for pat in _NEGATIVE_PATTERNS:
        if re.search(pat, tb_norm) and not re.search(r"специфик|ведомост\w*\s+о[бд][ъь]?ем|\bведомост\w*\s+ра[бд]от\b", tb_norm):
            return TableClassification("ignore", f"negative_title_block:{pat}", h_rows)

    # Strong header signals for Specification (materials)
    mat_hdr = 0
    if re.search(r"\bп[оo]з\.?\b|\bn_?з|\bп_?3\b", header_joined):
        mat_hdr += 2
    if re.search(r"марка|\bобознач|опросн|наименован\w*\s+(?:и\s+техническ|оборудован|материал)", header_joined):
        mat_hdr += 3
    if re.search(r"код\s+продукц", header_joined):
        mat_hdr += 3
    if re.search(r"поставщ|постабщ", header_joined):
        mat_hdr += 2
    if re.search(r"масса|мосса", header_joined):
        mat_hdr += 2
    if re.search(r"техническ\w*\s+характер", header_joined):
        mat_hdr += 2
    if n_cols >= 8:
        mat_hdr += 2

    # Strong title-block signals
    if re.search(r"специфик", tb_norm):
        mat_hdr += 4

    # Strong header signals for Bill of Quantities (works)
    wrk_hdr = 0
    if re.search(r"наименован\w*\s+ра[бд]от|вид\w*\s+ра[бд]от", header_joined):
        wrk_hdr += 4
    if re.search(r"ведомост\w*\s+о[бд][ъь]?ем\w*\s+(?:ра[бд]от|смр|строительно[\s-]+монтажных)|\bведомост\w*\s+строительно[\s-]+монтажных\s+ра[бд]от\b|\bведомост\w*\s+ра[бд]от\b", tb_norm):
        wrk_hdr += 5
    if re.search(r"ведомост\w*\s+(?:дорожн\w*\s+знак\w*|огражден\w*|водопропускн\w*\s+труб\w*)", tb_norm):
        wrk_hdr += 3
    if re.search(r"(?<![а-яёa-z])кол(?:-?[вб]о|\.)(?![а-яёa-z])", header_joined) and not re.search(r"марка|поставщ|масса", header_joined):
        wrk_hdr += 2
    if re.search(r"(?:ед|ed)\.?\s*[иu][з3]м|\bед\b", header_joined) and 4 <= n_cols <= 6:
        wrk_hdr += 2

    if mat_hdr >= 5 and mat_hdr > wrk_hdr:
        return TableClassification("materials", f"mat_score={mat_hdr},wrk_score={wrk_hdr}", h_rows)
    if wrk_hdr >= 5 and wrk_hdr > mat_hdr:
        return TableClassification("works", f"wrk_score={wrk_hdr},mat_score={mat_hdr}", h_rows)

    # Continuation heuristic across pages when title block has only drawing code / sheet number
    if prev_kind in ("materials", "works") and prev_n_cols == n_cols and prev_widths_ratio:
        diffs = [abs(a - b) for a, b in zip(col_widths_ratio, prev_widths_ratio)]
        if max(diffs) <= 0.08:
            return TableClassification(prev_kind, f"continuation_of_{prev_kind}", h_rows)

    return TableClassification("ignore", f"low_confidence(mat={mat_hdr},wrk={wrk_hdr},cols={n_cols})", h_rows)