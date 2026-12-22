"""General GOST/SPDS parsing for Specification (materials) and Bill of Quantities (works)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .classifier import is_column_number_row, is_title_block_row


@dataclass
class TableCell:
    text: str
    score: float
    alignment: dict[str, float]


@dataclass
class ParsedRow:
    cells: list[TableCell]


# ---------------------------------------------------------------------------
# Number & unit normalization
# ---------------------------------------------------------------------------

_UNIT_LATIN_TO_CYR = str.maketrans({
    "m": "м", "M": "м",
    "k": "к", "K": "к",
    "a": "а", "A": "а",
    "b": "в", "B": "в",
    "c": "с", "C": "с",
    "e": "е", "E": "е",
    "o": "о", "O": "о",
    "p": "р", "P": "р",
    "t": "т", "T": "т",
    "x": "х", "X": "х",
    "y": "у", "Y": "у",
})

# Common OCR confusions restricted strictly to short unit cells
_UNIT_EXACT_MAP = {
    "шт": "шт",
    "шm": "шт",
    "wm": "шт",
    "um": "шт",
    "щт": "шт",
    "шт.": "шт",
    "м": "м",
    "пм": "п.м",
    "п.м": "п.м",
    "п/м": "п.м",
    "мп": "м.п",
    "м.п": "м.п",
    "м.п.": "м.п",
    "м.пог": "м.п",
    "м.пог.": "м.п",
    "погм": "пог.м",
    "пог.м": "пог.м",
    "пог.м.": "пог.м",
    "100п.м": "100п.м",
    "1000п.м": "1000п.м",
    "100м.п": "100м.п",
    "1000м.п": "1000м.п",
    "100пог.м": "100пог.м",
    "1000пог.м": "1000пог.м",
    "тыс.м3": "тыс.м3",
    "тыс.м2": "тыс.м2",
    "скл.м3": "скл.м3",
    "складочныйм3": "скл.м3",
    "10складочныхм3": "10скл.м3",
    "м3плотн": "м3плотн",
    "м3насып": "м3насып",
    "м3упл": "м3упл",
    "т/км": "т/км",
    "ткм": "т/км",
    "тонно-км": "т/км",
    "кг/м2": "кг/м2",
    "кг/м3": "кг/м3",
    "л/м2": "л/м2",
    "л/м3": "л/м3",
    "г/м2": "г/м2",
    "г/м3": "г/м3",
    "т/м3": "т/м3",
    "т/м": "т/м",
    "кг/км": "кг/км",
    "м3/км": "м3/км",
    "авто-маш.-ч": "авто-маш.-ч",
    "автомаш.-ч": "авто-маш.-ч",
    "маш.-см": "маш.-см",
    "маш-см": "маш.-см",
    "маш.см": "маш.-см",
    "смена": "смена",
    "смены": "смена",
    "сут": "сут",
    "сутки": "сут",
    "час": "ч",
    "ч": "ч",
    "100маш.-ч": "100маш.-ч",
    "100чел.-ч": "100чел.-ч",
    "100т": "100т",
    "1000т": "1000т",
    "10т": "10т",
    "1т": "т",
    "1км": "км",
    "100л": "100л",
    "1000л": "1000л",
    "м2": "м2",
    "м²": "м2",
    "м^2": "м2",
    "квм": "м2",
    "кв.м": "м2",
    "м3": "м3",
    "м³": "м3",
    "м^3": "м3",
    "кубм": "м3",
    "куб.м": "м3",
    "мв": "м3",
    "мз": "м3",
    "км": "км",
    "кг": "кг",
    "т": "т",
    "га": "га",
    "компл": "компл",
    "комплект": "компл",
    "к-т": "компл",
    "к-кт": "компл",
    "комп": "компл",
    "комп/": "компл",
    "компл1": "компл",
    "изм": "изм",
    "изм.": "изм",
    "измерение": "изм",
    "измерений": "изм",
    "измерения": "изм",
    "упак": "упак",
    "упаковка": "упак",
    "пач": "пач",
    "пачка": "пач",
    "кор": "кор",
    "коробка": "кор",
    "бухта": "бухта",
    "рулон": "рулон",
    "мешок": "мешок",
    "банка": "банка",
    "100шт": "100шт",
    "1000шт": "1000шт",
    "тыс.шт": "тыс.шт",
    "маш.-ч": "маш.-ч",
    "маш-ч": "маш.-ч",
    "маш.ч": "маш.-ч",
    "чел.-ч": "чел.-ч",
    "чел-ч": "чел.-ч",
    "чел.ч": "чел.-ч",
    "кмкаб": "км.каб",
    "км.каб": "км.каб",
    "км.каб.": "км.каб",
    "кмтр": "км.тр",
    "км.тр": "км.тр",
    "км.тр.": "км.тр",
    "кмленты": "км.ленты",
    "км.ленты": "км.ленты",
    "участок": "участок",
    "уч": "уч",
    "стр.дл": "стр.дл",
    "стр.дл.": "стр.дл",
}

# Canonical Russian unit prefixes are kept inside _UNIT_EXACT_PREFIXES / is_valid_unit()


_NRR_QUALIFIER_STEMS = (
    r"(?:покрыти|основани|грунт|смес|дорог|лини|транше|шв|трещин|труб|железобетон|бетон|сборн|"
    r"конструкц|поверхност|площад|канал|дренаж|бортов|бордюр|тротуар|мощени|обочин|корыт|кладк|"
    r"битум|арматур|песк|щебн|лесоматериал|древесин|уплотн|подготов|укрепл|канав|сва[ий]|живой|"
    r"одноочков|шин|лотк|перил|подъем|опускан|ворон|водосброс|срезан|стальн|термопластик|смотров|"
    r"рельс|подмост|пролетн|металл|пут|насып|трос|проход|бровк|холост|проезж|снег|изгород|"
    r"колот|мокр|рыхл|мерзл|спланирован|изолируем|окрашиваем|облицовк|подзор|отмост|перекрыт|"
    r"струн|сброс|примыкан|острижен|сопряжен|камн|добавк|пульпопровод|упор|коллектор|плашкоут|"
    r"неинвентарн|лент|кабел|креплени|уложенн|заземлени|мостов|материал|подушк|добавок|прорез|оросител|"
    r"по\s+наружн|по\s+проектн|в\s+деле|проем|раствор|перегород|оштукатуриваем|опалубливаем|обделк|"
    r"отделываем|скважин|продавливан|огражден|оград\b|кровл|облицовываем|стен[ыа]?|затягиваем|кожух|"
    r"балласт|забивк|ремонтируем|развернут|обшивк|обрабатываем|постел|пола?\b|тоннел|прокладк|бурени|"
    r"конструктивн|одноколейн|тюбинг|фасонн|извлеченн|изоляци|обетонирован|усилени|футеровк|ствол|"
    r"заделк|цементируем|закладн|обойм|заполнен|монтируем|детал|ям\b|груз|перемещен|штанг|откачк|"
    r"наружн|оконн|дверн|по\s+высот|за\s+вычет|откос|\()"
)

_UNIT_SCALED_QUALIFIER_RE = re.compile(
    r"^((?:1|10|100|1000)\s*(?:м[23]|м|км|т|кг|л|га|шт|п\.?м|м\.?п|пог\.?м|чел\.?-?ч|маш\.?-?ч)\.?|тыс\.?\s*(?:м[23]|шт|т)\.?)"
    r"\s+(?!(?:п|пог|плотн|насып|упл)(?:[.,;]|$))"
    + _NRR_QUALIFIER_STEMS
    + r".*$",
    re.IGNORECASE,
)

_UNIT_BASE_QUALIFIER_RE = re.compile(
    r"^(м[23]|км|т|м)\s+"
    r"(?!(?:плотн|насып|упл)(?:[.,;]|$))"
    + _NRR_QUALIFIER_STEMS
    + r".*$",
    re.IGNORECASE,
)

_UNIT_COUNTABLE_NRR = frozenset({
    "опора", "опор", "одиночныхопор", "дерево", "деревьев", "пень", "пней", "знак", "знаков",
    "яма", "ям", "шпала", "шпал", "рез", "резов", "перерез", "перерезов", "стык", "стыков",
    "светильник", "колодец", "фундамент", "уборная", "переход", "пересечение",
    "подстанция", "котлован", "стойка", "стоек", "подкос", "подкосов",
    "приставка", "приставок", "куст", "кустов", "крепление", "креплений",
    "проход", "проходов", "хлыст", "хлыстов", "колонок-поглотителей",
    "пролетноестроение", "балкапролетногостроения", "опорнаячасть",
    "иглофильтр", "оголовок", "оттяжка", "ригель", "плита", "заземлитель",
    "перемычка", "перемычки", "разъезд", "ответвление", "соединение",
    "изделие", "отверстие", "отверстий", "прибор", "приборов", "место", "мест",
    "рама", "рам", "анкер", "анкеров", "хомут", "хомутов", "компенсатор",
    "переезд", "врезка", "мачта", "узел", "стрелочныйперевод", "деталь",
    "блок", "секция", "кран", "зонт", "бак", "траверса", "котел", "котлов",
    "колонна", "свая", "комплектовштанг", "деревьевиликустарников",
})

_UNIT_RATE_SLASH_RE = re.compile(
    r"(?i)(?<![а-яёa-z])(?:(т)\s*/\s*(км|м3|м|ч)|(кг|г)\s*/\s*(м[23]|км)|(л)\s*/\s*(м[23])|(м3)\s*/\s*(км|ч))(?![а-яёa-z0-9])"
)


def normalize_unit(raw: str) -> str:
    """Canonicalize Russian engineering measurement units."""
    if not raw:
        return ""
    s = raw.strip().strip("|\\").strip()
    if " " in s:
        m_glued = re.match(
            r"^([^\d\s]+(?:[²³23])?)\.?\s+(?:\d+(?:[.,]\d+)?[*]*)$",
            s,
        )
        if m_glued:
            cand_prefix = m_glued.group(1)
            last_tok = s.split()[-1]
            if not (
                cand_prefix.lower() in ("м", "m")
                and re.fullmatch(r"[23]+", last_tok)
            ) and is_valid_unit(normalize_unit(cand_prefix)):
                s = cand_prefix
    # Replace unicode superscripts & Greek lookalikes
    s = s.replace("²", "2").replace("³", "3").replace("⁰", "0").replace("¹", "1")
    s = s.replace("δ", "б").replace("Δ", "А").replace("β", "в").replace("α", "а")
    s = s.replace("κ", "к").replace("Κ", "К")
    # Strip trailing NRR object qualifiers before collapsing whitespace (e.g. "1000 м2 покрытия" -> "1000м2")
    s_spaced = re.sub(r"\s+", " ", s).strip().rstrip(".,;")
    m_sq = _UNIT_SCALED_QUALIFIER_RE.match(s_spaced)
    if m_sq:
        s = m_sq.group(1)
    else:
        m_bq = _UNIT_BASE_QUALIFIER_RE.match(s_spaced)
        if m_bq:
            s = m_bq.group(1)
        elif re.match(r"^сутки\s+откачки\b", s_spaced, flags=re.IGNORECASE):
            s = "сут"
        elif re.match(r"^фундамент\s*\(", s_spaced, flags=re.IGNORECASE):
            s = "фундамент"
        elif re.match(r"^10\s*складочных\s*м3\b", s_spaced, flags=re.IGNORECASE):
            s = "10скл.м3"
        elif re.match(r"^складочный\s*м3\b", s_spaced, flags=re.IGNORECASE):
            s = "скл.м3"
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Za-zА-Яа-яЁё0-9./²³^-]+", "", s)
    s = s.rstrip(".")
    if not s or re.fullmatch(r"-+", s):
        return ""
    low = s.lower()
    if low in _UNIT_EXACT_MAP:
        return _UNIT_EXACT_MAP[low]

    # Translate Latin lookalikes to Cyrillic for Russian unit matching
    cyr = low.translate(_UNIT_LATIN_TO_CYR)
    cyr = cyr.replace("..", ".")
    if cyr in _UNIT_EXACT_MAP:
        return _UNIT_EXACT_MAP[cyr]

    # Handle OCR variants like "км.каб" / "км.тр" with trailing/middle noise
    if re.fullmatch(r"[кk][мm]\.?[кk]+[аa][бвδ6b][ьи]?", low):
        return "км.каб"
    if re.fullmatch(r"[кk][мm]\.?[тшмmn][рp]", low):
        return "км.тр"
    if re.fullmatch(r"[кk][мm]\.?л[еe]нт[ыи]", low):
        return "км.ленты"
    if re.fullmatch(r"[cс][тm][рp]\.?[даa][лn]", low):
        return "стр.дл"
    if re.fullmatch(r"[уy]ч[аa][сc][тm][оo][кk]", low):
        return "участок"
    if re.fullmatch(r"[шuwщ][тtm]", low):
        return "шт"
    if re.fullmatch(r"[кk]-?[кk][тtm]", low):
        return "компл"
    if re.fullmatch(r"[кk][оo0][мm][пn](?:л[1li]?|/)?", low):
        return "компл"
    if re.fullmatch(r"[иu]з[мm]\.?", low):
        return "изм"
    if re.fullmatch(r"[кk][г2g]", low):
        return "кг"
    if re.fullmatch(r"[гr][аa]", low):
        return "га"
    if re.fullmatch(r"[пn]\.?[мm]|[pр]\.[мm]", low):
        return "п.м"
    if re.fullmatch(r"100[пnрp]\.?[мm]", low):
        return "100п.м"
    if re.fullmatch(r"[бв6bδ][уy][хx][тm][аa]?", low):
        return "бухта"
    if re.fullmatch(r"[уy][пn][аa][кk](?:[оo][вb][кk][аa])?", low):
        return "упак"
    if re.fullmatch(r"[мm][2²]+", low):
        return "м2"
    if re.fullmatch(r"[мm][3³вз]+", low):
        return "м3"

    # Keep compound units like "100м" or "км.каб"
    if re.fullmatch(r"\d+\s*м", cyr):
        return cyr.replace(" ", "")
    return cyr


_UNIT_EXACT_PREFIXES = (
    "шт", "м", "м2", "м3", "км", "кг", "т", "г", "л", "га", "п.м", "м.п", "пог.м",
    "компл", "участок", "стр.дл", "уч",
    "пар", "ед", "уп", "упак", "пач", "кор", "бухт", "бухта", "рул", "рулон",
    "мешок", "банка", "лист", "изд", "изм",
    "100шт", "1000шт", "100п.м", "1000п.м", "100м.п", "1000м.п", "100пог.м", "1000пог.м",
    "тыс.шт", "тыс.м3", "тыс.м2", "маш.-ч", "чел.-ч", "маш.-см", "авто-маш.-ч",
    "100маш.-ч", "100чел.-ч", "смена", "сут", "ч",
    "скл.м3", "10скл.м3", "м3плотн", "м3насып", "м3упл",
    "т/км", "кг/м2", "кг/м3", "л/м2", "л/м3", "г/м2", "г/м3", "т/м3", "т/м", "кг/км", "м3/км",
)


_COUNTABLE_SCALED_UNITS = (
    "деревьев", "деревьевиликустарников", "пней", "опор", "одиночныхопор", "знаков",
    "ям", "шпал", "резов", "перерезов", "стыков", "стоек", "подкосов", "приставок",
    "кустов", "креплений", "проходов", "хлыстов", "колонок-поглотителей",
    "перемычки", "перемычек", "отверстий", "приборов", "мест", "рам", "анкеров",
    "хомутов", "котлов", "комплектовштанг",
)
_COUNTABLE_SCALED_RE = re.compile(
    r"(?:10|100|1000)(?:" + "|".join(_COUNTABLE_SCALED_UNITS) + r")"
)


def export_valid_units() -> list[str]:
    """Return sorted canonical valid units (exact + NRR multiplier forms) for Studio UI anomaly sync."""
    merged = set(_UNIT_EXACT_PREFIXES) | set(_UNIT_EXACT_MAP.values()) | set(_UNIT_COUNTABLE_NRR)
    merged.update({"т/ч", "к-т", "к-кт", "м.пог", "п/м", "тыс.м", "тыс.т"})
    for mult in ("1", "10", "100", "1000"):
        for base in ("м", "м2", "м3", "км", "т", "кг", "л", "га", "шт", "п.м", "м.п", "пог.м", "чел.-ч", "маш.-ч", "скл.м3"):
            merged.add(f"{mult}{base}")
    for mult in ("10", "100", "1000"):
        for base in _COUNTABLE_SCALED_UNITS:
            merged.add(f"{mult}{base}")
    return sorted(u for u in merged if u)


def is_valid_unit(u: str) -> bool:
    if not u:
        return False
    low = u.lower().rstrip(".")
    if low in _UNIT_EXACT_MAP or low in _UNIT_EXACT_PREFIXES or low in _UNIT_COUNTABLE_NRR:
        return True
    if any(low.startswith(p + ".") for p in ("км", "п", "стр", "шт", "уч", "компл", "изд", "ед", "уп", "скл")):
        return len(low) <= 16
    if re.fullmatch(r"(?:1|10|100|1000)(?:м[23]?|км|т|кг|л|га|шт|п\.?м|м\.?п|пог\.?м|чел\.?-?ч|маш\.?-?ч|скл\.?м3)", low):
        return True
    if _COUNTABLE_SCALED_RE.fullmatch(low):
        return True
    if re.fullmatch(r"(?:пог\.?м|м\.?п|м\.?пог|п/м|маш\.?-?ч|чел\.?-?ч|маш\.?-?см|авто-?маш\.?-?ч|тыс\.?(?:шт|м[23]?|т)|к-?кт|к-т)", low):
        return True
    if re.fullmatch(r"(?:т/(?:км|м3|м|ч)|(?:кг|г)/(?:м[23]|км)|л/м[23]|м3/(?:км|ч))", low):
        return True
    return False


_NUM_LOOKALIKES = str.maketrans({
    "О": "0",
    "о": "0",
    "O": "0",
    "o": "0",
    "з": "3",
    "З": "3",
    "l": "1",
    "I": "1",
})


def _clean_number_str(s: str) -> str:
    s = s.strip()
    s = s.replace("\u00a0", "").replace(" ", "")
    s = s.replace("−", "-").replace("–", "-").replace("—", "-")
    # Common OCR digit confusions ONLY inside numeric cells
    return s.translate(_NUM_LOOKALIKES)


_FOREMAN_MARK_RE = re.compile(r"[✓✔√*•·]+")
_FOREMAN_NOTE_RE = re.compile(
    r"(?:ok|ок|да|верно|утв\.?|про[вб]ер\w*|уточн\w*|прин\w*)[.!?,]*",
    re.IGNORECASE,
)


def _has_invalid_digit_spaces(text: str) -> bool:
    """Reject space-separated multi-row numbers ('64 8', '32 12') while allowing Russian thousands ('1 250,75')."""
    t = re.sub(r"\s*([.,])\s*", r"\1", (text or "").strip()).rstrip("*.").strip()
    t_norm = t.translate(_NUM_LOOKALIKES)
    if not re.search(r"\d[\s\u00a0]+\d", t_norm):
        return False
    return not bool(re.fullmatch(r"\d{1,3}(?:[\s\u00a0]+\d{3})+(?:[.,]\d+)?", t_norm))


def _has_real_digit_or_single_one(text: str) -> bool:
    """Require >=1 real ASCII digit, or a single OCR lookalike ('I'/'l'/'З'/'з') — blocks 'llo'->110."""
    t = (text or "").strip().rstrip("*.").strip()
    if not t:
        return False
    if any("0" <= ch <= "9" for ch in t):
        return True
    return len(t) == 1 and t in ("I", "l", "З", "з")


def parse_qty(raw: str) -> int | float | None:
    """Parse a single quantity string. Returns None for blanks, dashes, or <= 0."""
    if not raw:
        return None
    raw_clean = raw.strip().strip("|\\").strip()
    if not raw_clean:
        return None
    m = None
    if _has_real_digit_or_single_one(raw_clean) and not _has_invalid_digit_spaces(raw_clean):
        s = _clean_number_str(raw_clean)
        if not s or re.fullmatch(r"-+", s):
            return None
        # Strip trailing OCR punctuation / GOST footnote asterisks (e.g. '4.' -> '4', '10*' -> '10')
        s = s.replace(",", ".").rstrip("*.")
        m = re.fullmatch(r"(\d+(?:\.\d+)?)", s)
    if not m:
        # Fallback: strip strictly leading/trailing foreman approval marks ('16,5 OK', '√ 2,18 OK', '124 проверено')
        toks = raw_clean.split()
        while toks and (_FOREMAN_MARK_RE.fullmatch(toks[0]) or _FOREMAN_NOTE_RE.fullmatch(toks[0])):
            toks.pop(0)
        while toks and (_FOREMAN_MARK_RE.fullmatch(toks[-1]) or _FOREMAN_NOTE_RE.fullmatch(toks[-1])):
            toks.pop()
        if not toks:
            return None
        joined = " ".join(toks)
        if not _has_real_digit_or_single_one(joined) or _has_invalid_digit_spaces(joined):
            return None
        s2 = _clean_number_str(joined)
        if not s2 or re.fullmatch(r"-+", s2):
            return None
        s2 = s2.replace(",", ".").rstrip("*.")
        m = re.fullmatch(r"(\d+(?:\.\d+)?)", s2)
        if not m:
            return None
    val = float(m.group(1))
    if val <= 0:
        return None
    if abs(val - round(val)) < 1e-9:
        return int(round(val))
    return round(val, 6)


def expand_dual_values(raw_unit: str, raw_qty: str) -> list[tuple[str, int | float]]:
    """Expand slash-paired units/quantities such as ('шт./м²', '4/1') or ('м³', '-/1,5')."""
    u_str = (raw_unit or "").strip()
    q_str = (raw_qty or "").strip()
    if not u_str and not q_str:
        return []

    def _protect_rate(m: re.Match[str]) -> str:
        return m.group(0).replace("/", "\x00")

    u_norm_sup = u_str.replace("²", "2").replace("³", "3")
    u_protected = re.sub(r"(?i)(?<![а-яёa-z])п\s*/\s*м(?![а-яёa-z])", "п.м", u_norm_sup)
    u_protected = _UNIT_RATE_SLASH_RE.sub(_protect_rate, u_protected)
    u_parts = [p.replace("\x00", "/").strip() for p in u_protected.split("/") if p.strip()]
    q_parts = [p.strip() for p in q_str.replace("−", "-").replace("–", "-").replace("—", "-").split("/")]
    # Drop completely empty parts caused by stray leading/trailing spaces only if no slash
    if "/" in q_str:
        q_parts = [p.strip() for p in q_parts]
    else:
        q_parts = [q_str]

    pairs: list[tuple[str, int | float]] = []

    if len(u_parts) > 1 and len(q_parts) > 1 and len(u_parts) != len(q_parts):
        valid_u = [u for u in u_parts if is_valid_unit(normalize_unit(u))]
        if valid_u:
            u_parts = valid_u
        if len(u_parts) != len(q_parts):
            non_empty_q = [q for q in q_parts if parse_qty(q) is not None]
            if len(non_empty_q) == len(u_parts):
                q_parts = non_empty_q

    if len(u_parts) == len(q_parts) and len(u_parts) > 1:
        for up, qp in zip(u_parts, q_parts):
            nu = normalize_unit(up)
            nq = parse_qty(qp)
            if nu and nq is not None:
                pairs.append((nu, nq))
        return pairs

    if len(q_parts) > 1 and len(u_parts) == 1:
        nu = normalize_unit(u_parts[0])
        if nu:
            for qp in q_parts:
                nq = parse_qty(qp)
                if nq is not None:
                    pairs.append((nu, nq))
        return pairs

    if len(u_parts) > 1 and len(q_parts) > 1:
        for up, qp in zip(u_parts, q_parts):
            nu = normalize_unit(up)
            nq = parse_qty(qp)
            if nu and nq is not None:
                pairs.append((nu, nq))
        return pairs

    # Single value fallback (also handle unit accidentally containing slash when qty has 1 value)
    nu = normalize_unit(u_parts[0]) if u_parts else ""
    nq = parse_qty(q_parts[0]) if q_parts else None
    if nu and nq is not None:
        return [(nu, nq)]
    return []


# ---------------------------------------------------------------------------
# Text normalization helpers
# ---------------------------------------------------------------------------

def _clean_text(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    s = s.replace("“", '"').replace("”", '"').replace("„", '"')
    # Fix OCR 'δ' -> 'б' and Greek 'κ' -> 'к' adjacent to ASCII/Cyrillic letters
    s = re.sub(r"(?<=[A-Za-zА-Яа-яЁё])δ|δ(?=[A-Za-zА-Яа-яЁё])", "б", s)
    s = re.sub(r"(?<=[A-Za-zА-Яа-яЁё])κ|κ(?=[A-Za-zА-Яа-яЁё])", "к", s)
    s = re.sub(r"^(?:\|\s*|\]\s+)+", "", s)
    s = re.sub(r"(?:\s*\|)+$", "", s)
    return s.strip()


_MIXED_LAT_TO_CYR = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К",
    "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
})

_UNIQUELY_LATIN = set("DFGIJLNQRSUVWZdfgijlnqrsuvwz")
_LAT_HOMOGLYPHS_ONLY = set("ABCEHKMOPTXYaceopxy")
_CYR_SKELETON_MAP = str.maketrans({
    "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K",
    "М": "M", "О": "O", "Р": "P", "Т": "T", "Х": "X", "У": "Y",
    "а": "a", "с": "c", "е": "e", "о": "o", "р": "p", "х": "x", "у": "y",
})


def _unify_mixed_cyr_token(match: re.Match[str]) -> str:
    tok = match.group(0)
    # Only convert Latin homoglyphs inside hyphen/digit-bridged tokens that already
    # contain >=1 Cyrillic letter and zero uniquely Latin letters (safe for IP65/LC/SDR).
    if any("\u0400" <= ch <= "\u04ff" for ch in tok) and not any(ch in _UNIQUELY_LATIN for ch in tok):
        return tok.translate(_MIXED_LAT_TO_CYR)
    return tok


def _normalize_mark(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    if not s or not any(ch.isalnum() for ch in s):
        return ""
    # Normalize common italic OCR substitutions in engineering marks
    s = s.replace("Φ", "ф").replace("φ", "ф").replace("ϕ", "ф").replace("Ø", "ф").replace("ø", "ф")
    s = re.sub(r"\$(?=\d)", "ф", s)
    s = re.sub(r"\bTY(?=\s+(?:BY|РБ|РФ|\d))", "ТУ", s)
    s = re.sub(r"[A-Za-zА-Яа-яЁё0-9\-]+", _unify_mixed_cyr_token, s)
    # Digit '3' inside uppercase Cyrillic letter sequences of length >= 4 is OCR confusion for 'З'
    s = re.sub(r"(?<=[А-ЯЁ]{2})3(?=[А-ЯЁ])|(?<=[А-ЯЁ])3(?=[А-ЯЁ]{2})", "З", s)
    return s.strip()


_LATIN_TECH_STOP = frozenset({
    "CAT", "MAX", "MIN", "COM", "TOP", "BOX", "APP", "MAP", "CAP", "TAP",
    "PRO", "ECO", "EXT", "AMP", "OHM", "RPM", "ATM", "BAR", "CAM", "MAC",
    "TCP", "HEX", "RAW", "RAM", "ROM", "EXP", "MIX", "AUX",
})


def resolve_document_mark_consensus(
    materials: list[dict[str, Any]],
    works: list[dict[str, Any]],
) -> None:
    """Resolve ambiguous all-homoglyph Latin mark tokens using UTS #39 skeletons from the same PDF.

    Only acts on uppercase tokens composed 100% of visual Latin/Cyrillic homoglyphs (len >= 3)
    whose exact visual skeleton already appears in Cyrillic elsewhere in the same document.
    Genuine Latin tokens (DF, IP65, DU-200, UV/LED, BY, CAT-5e) are never modified.
    """
    counts: dict[str, dict[str, int]] = {}
    corpus_texts: list[str] = []
    for w in works:
        corpus_texts.append(w.get("name", ""))
    for m in materials:
        corpus_texts.append(m.get("name", ""))
        corpus_texts.append(m.get("mark", ""))

    for text in corpus_texts:
        for m_tok in re.finditer(r"[A-Za-zА-Яа-яЁё]{3,}", text or ""):
            tok = m_tok.group(0)
            if not tok.isupper():
                continue
            if len(tok) < 4:
                after = m_tok.string[m_tok.end():m_tok.end() + 1]
                before = m_tok.string[m_tok.start() - 1:m_tok.start()] if m_tok.start() > 0 else ""
                if not ((after and (after.isdigit() or after == "-")) or (before and (before.isdigit() or before == "-"))):
                    continue
            if any("\u0400" <= ch <= "\u04ff" for ch in tok) and not any(ch in _UNIQUELY_LATIN for ch in tok):
                canon_cyr = tok.translate(_MIXED_LAT_TO_CYR)
                skel = canon_cyr.translate(_CYR_SKELETON_MAP).upper()
                bucket = counts.setdefault(skel, {})
                bucket[canon_cyr] = bucket.get(canon_cyr, 0) + 1

    consensus = {
        skel: max(b.items(), key=lambda kv: kv[1])[0]
        for skel, b in counts.items()
    }
    if not consensus:
        return

    def _replace_tok(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok in _LATIN_TECH_STOP:
            return tok
        if len(tok) < 3 or not tok.isupper() or not all(ch in _LAT_HOMOGLYPHS_ONLY for ch in tok):
            return tok
        if re.match(r"-\d+[A-Za-z]", match.string[match.end():]):
            return tok
        return consensus.get(tok, tok)

    for m in materials:
        mark = m.get("mark", "")
        if mark:
            m["mark"] = re.sub(r"\b[A-Z]{3,}\b", _replace_tok, mark)


def _is_dash_prefixed(text: str) -> tuple[bool, str]:
    t = text.strip()
    m = re.match(r"^[-–—−•·*+]\s*([0-9]?[А-Яа-яЁёA-Za-z].*)$", t)
    if m:
        return True, m.group(1).strip()
    m2 = re.match(r"^[-–—−•·*+]\s+(.+)$", t)
    if m2:
        return True, m2.group(1).strip()
    return False, t


_SUMMARY_HOMOGLYPHS = str.maketrans({
    "a": "а",
    "b": "в",
    "c": "с",
    "e": "е",
    "h": "н",
    "k": "к",
    "m": "м",
    "o": "о",
    "p": "р",
    "r": "г",
    "t": "т",
    "x": "х",
    "y": "у",
})


def _is_summary_row(name: str) -> bool:
    t = (name or "").strip().lower().replace("ё", "е").translate(_SUMMARY_HOMOGLYPHS)
    if not t:
        return False
    return bool(re.match(r"^(?:итого|всего|в\s*том\s+числе|в\s+т\.?\s*ч\.?)(?:\b|[\s:.,])", t))


def _is_centered(alignment: dict[str, float]) -> bool:
    if not alignment or alignment.get("has_ink", 0.0) < 0.5:
        return False
    lg = alignment.get("left_gap", 0.0)
    rg = alignment.get("right_gap", 0.0)
    co = alignment.get("center_offset", 1.0)
    return lg > 0.12 and rg > 0.12 and co < 0.12


def _uppercase_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    upper = sum(1 for c in letters if c.isupper())
    return upper / float(len(letters))


def _is_required_materials_header(text: str) -> bool:
    low = text.lower().replace("ё", "е")
    return bool(
        re.search(r"потребн\w*\s+кол", low)
        or re.search(r"потребност\w*\s+в\s+материал", low)
        or re.search(r"расход\s+материал", low)
    )


def _is_centered_mark_section_heading(mark: str) -> bool:
    """Detect full-width centered GOST section headings whose text landed in the mark column."""
    t = (mark or "").strip()
    if not t:
        return False
    if re.search(r"(?:гост|ту|ост|din|iso|iec|ip\d|\d{3,})", t, re.IGNORECASE):
        return False
    if re.match(r"^(?:\d+\.\s+|раздел\s+\d+)[А-ЯЁ\s\-]{4,}$", t):
        return True
    if any(ch.isdigit() or ch in "/\\" for ch in t):
        return False
    if re.search(r"[A-Za-z]", t):
        return False
    cyr_letters = [ch for ch in t if "А" <= ch <= "Я" or "а" <= ch <= "я" or ch in ("Ё", "ё")]
    words = [w for w in re.split(r"\s+", t) if len(w) >= 2]
    return len(cyr_letters) >= 8 and _uppercase_ratio(t) >= 0.85 and len(words) >= 2


def _is_section_heading_materials(
    name: str,
    pos: str,
    alignment: dict[str, float] | None = None,
    has_unit_and_qty: bool = False,
    has_mark: bool = False,
) -> bool:
    """Detect GOST Specification section headings like 'ОБЩАЯ ЧАСТЬ', '1. ОБОРУДОВАНИЕ'."""
    _ = alignment
    if not name:
        return False
    # Dotted item numbers like '1.1', '5.2' are always items, never section headings
    if re.fullmatch(r"\d+\.\d+(?:\.\d+)*", pos.strip()):
        return False
    # Integer/alnum pos ('1', '1а', 'А1') overrides ALL-CAPS heading when unit+qty are present
    if has_unit_and_qty and _is_pos_like(pos):
        return False
    # Unnumbered ALL-CAPS item carrying unit+qty AND a mark (with no section-number prefix like '2. ')
    if (
        has_unit_and_qty
        and has_mark
        and not pos.strip()
        and not re.match(r"^\d+\.?\s+", name.strip())
    ):
        return False
    # Leading X.Y inside name means item row
    if re.match(r"^\d+\.\d+\s+", name.strip()):
        return False
    up_ratio = _uppercase_ratio(name)
    letters = sum(1 for c in name if c.isalpha())
    if letters >= 4 and up_ratio >= 0.78:
        return True
    # Pattern like "1. ОБОРУДОВАНИЕ" or "2. МАТЕРИАЛЫ"
    if re.match(r"^\d+\.?\s+[А-ЯЁ\s\-]{4,}$", name.strip()):
        return True
    return False


def _extract_leading_pos(name: str) -> tuple[str, str]:
    """Split leading '1.1 Name...' into ('1.1', 'Name...') when CAD puts pos in name col."""
    m = re.match(r"^(\d+\.\d+(?:\.\d+)*)\s+(.+)$", name.strip())
    if m:
        return m.group(1), m.group(2).strip()
    return "", name.strip()


def _is_pos_like(s: str) -> bool:
    t = s.strip().rstrip(".)")
    if not t or len(t) > 10:
        return False
    return bool(re.fullmatch(r"(?:\d+(?:\.\d+)*[а-яёa-z]?|[а-яёa-z]-?\d+(?:\.\d+)*)", t, flags=re.IGNORECASE))


# ---------------------------------------------------------------------------
# Dynamic column role mapping
# ---------------------------------------------------------------------------

_HDR_HOMOGLYPHS = str.maketrans({
    "a": "а", "b": "в", "c": "с", "e": "е", "h": "н", "k": "к",
    "m": "м", "o": "о", "p": "р", "t": "т", "x": "х", "y": "у",
})


def _norm_header_cyr(text: str) -> str:
    return text.lower().replace("ё", "е").translate(_HDR_HOMOGLYPHS)


def _assign_default(roles: dict[str, int], key: str, idx: int, n_cols: int) -> None:
    if key not in roles and 0 <= idx < n_cols and idx not in roles.values():
        roles[key] = idx


def map_materials_columns(header_rows: list[list[str]], n_cols: int) -> dict[str, int]:
    """Map column indices for GOST Specification table (Поз, Наименование, Марка, Ед, Кол)."""
    combined = [""] * n_cols
    for r in header_rows:
        for c in range(min(n_cols, len(r))):
            combined[c] += " " + r[c].lower().replace("ё", "е")

    roles: dict[str, int] = {}
    for c, txt in enumerate(combined):
        t_raw = txt.strip()
        t = _norm_header_cyr(t_raw)
        if "pos" not in roles and re.search(r"\bп[оo0][з3]|п_?з|\bп_?3\b", t):
            roles["pos"] = c
        elif "name" not in roles and re.search(r"наименов|характер", t):
            roles["name"] = c
        elif "mark" not in roles and re.search(r"марк|тип,|обознач|документ|опросн", t):
            roles["mark"] = c
        elif (
            "unit" not in roles
            and not re.search(r"масс|вес", t)
            and (
                re.search(r"един|ед\.?\s*[иu][з3]м|\bизме|\bед\b", t)
                or re.search(r"\b[еe][дd]\.?\s*[иu][з3][мm]|\bu3me", t_raw)
            )
        ):
            roles["unit"] = c
        elif "qty" not in roles and re.search(r"колич|(?<![а-яёa-z])кол(?:-?[вб]о|\.)(?![а-яёa-z])|честв|коли-", t):
            roles["qty"] = c

    # Standard GOST 21.110 Form 1 fallback (9 columns: 0=pos,1=name,2=mark,3=code,4=supp,5=unit,6=qty,7=mass,8=note)
    if n_cols == 9:
        _assign_default(roles, "pos", 0, n_cols)
        _assign_default(roles, "name", 1, n_cols)
        _assign_default(roles, "mark", 2, n_cols)
        _assign_default(roles, "unit", 5, n_cols)
        _assign_default(roles, "qty", 6, n_cols)
    elif n_cols == 8:
        _assign_default(roles, "pos", 0, n_cols)
        _assign_default(roles, "name", 1, n_cols)
        _assign_default(roles, "mark", 2, n_cols)
        _assign_default(roles, "unit", 5, n_cols)
        _assign_default(roles, "qty", 6, n_cols)
    elif n_cols >= 5:
        _assign_default(roles, "pos", 0, n_cols)
        _assign_default(roles, "name", 1, n_cols)
        _assign_default(roles, "mark", 2, n_cols)
        _assign_default(roles, "unit", min(n_cols - 2, 3), n_cols)
        _assign_default(roles, "qty", min(n_cols - 1, 4), n_cols)
    return roles


def map_works_columns(header_rows: list[list[str]], n_cols: int) -> dict[str, int]:
    """Map column indices for Bill of Quantities table (№, Наименование работ, Ед. изм., Кол-во)."""
    combined = [""] * n_cols
    for r in header_rows:
        for c in range(min(n_cols, len(r))):
            combined[c] += " " + r[c].lower().replace("ё", "е")

    roles: dict[str, int] = {}
    for c, txt in enumerate(combined):
        t_raw = txt.strip()
        t = _norm_header_cyr(t_raw)
        if "num" not in roles and re.search(r"№|п\.?п|п/п|n/n|n\.n|non|\bnn\b", t_raw):
            roles["num"] = c
        elif "name" not in roles and re.search(r"наименов|вид\w*\s+ра[бд]от|описан", t):
            roles["name"] = c
        elif (
            "unit" not in roles
            and not re.search(r"масс|вес", t)
            and (re.search(r"\bед\.?\s*|изм", t) or "u3m" in t_raw or re.search(r"\b[еe][дd]\.?\s*[иu][з3][мm]", t_raw))
        ):
            roles["unit"] = c
        elif "qty" not in roles and re.search(r"(?<![а-яёa-z])кол(?:-?[вб]о|\.)(?![а-яёa-z])|об[ъь]?ем|колич", t):
            roles["qty"] = c

    if n_cols >= 4:
        _assign_default(roles, "num", 0, n_cols)
        _assign_default(roles, "name", 1, n_cols)
        _assign_default(roles, "unit", 2, n_cols)
        _assign_default(roles, "qty", 3, n_cols)
    return roles


# ---------------------------------------------------------------------------
# Specification (materials) parser
# ---------------------------------------------------------------------------

def _append_src_tag(
    tags: list[tuple[int, str, int, str]],
    page_num: int,
    table_file: str,
    row_idx: int,
    kind: str = "primary",
) -> None:
    """Append a row-provenance tag, upgrading 'context' to 'primary' on duplicate."""
    for idx, (pg, tf, r_i, kd) in enumerate(tags):
        if pg == page_num and tf == table_file and r_i == row_idx:
            if kd != "primary" and kind == "primary":
                tags[idx] = (pg, tf, r_i, "primary")
            return
    tags.append((page_num, table_file, row_idx, kind))


def _pack_source_spans(tags: list[tuple[int, str, int, str]]) -> list[dict[str, Any]]:
    """Group row-provenance tags into compact UI spans ordered by page/table/kind."""
    grouped: dict[tuple[int, str, str], set[int]] = {}
    order: list[tuple[int, str, str]] = []
    # Dedupe so a row never appears as both primary and context
    row_best: dict[tuple[int, str, int], str] = {}
    for pg, tf, r_i, kd in tags:
        rk = (pg, tf, r_i)
        if rk not in row_best or kd == "primary":
            row_best[rk] = "primary" if kd == "primary" else "context"
    for (pg, tf, r_i), kd in row_best.items():
        gk = (pg, tf, kd)
        if gk not in grouped:
            grouped[gk] = set()
            order.append(gk)
        grouped[gk].add(r_i)
    return [
        {"page": pg, "table": tf, "kind": kd, "rows": sorted(grouped[(pg, tf, kd)])}
        for pg, tf, kd in order
    ]


def parse_materials_table(
    rows: list[ParsedRow],
    page_num: int,
    col_roles: dict[str, int],
    header_rows: int,
    carry_over_item: dict[str, Any] | None = None,
    carry_over_items: list[dict[str, Any]] | None = None,
    return_group: bool = False,
    table_file: str = "",
    span_out: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], Any]:
    """Parse Specification rows into materials list with page provenance."""
    i_pos = col_roles.get("pos", 0)
    i_name = col_roles.get("name", 1)
    i_mark = col_roles.get("mark", 2)
    i_unit = col_roles.get("unit", 5)
    i_qty = col_roles.get("qty", 6)

    def _cell(row: ParsedRow, idx: int) -> TableCell:
        if 0 <= idx < len(row.cells):
            return row.cells[idx]
        return TableCell("", 0.0, {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0})

    items: list[dict[str, Any]] = []
    seed_group: list[dict[str, Any]] = []
    if carry_over_items:
        for x in carry_over_items:
            if x is not None:
                cloned = dict(x)
                if "_src" in x:
                    cloned["_src"] = list(x["_src"])
                seed_group.append(cloned)
    elif carry_over_item is not None:
        cloned = dict(carry_over_item)
        if "_src" in carry_over_item:
            cloned["_src"] = list(carry_over_item["_src"])
        seed_group = [cloned]
    if seed_group:
        items.extend(seed_group)
    last_item: dict[str, Any] | None = seed_group[-1] if seed_group else None
    last_items: list[dict[str, Any]] = list(seed_group)

    for r_idx, row in enumerate(rows):
        if r_idx < header_rows:
            continue
        texts = [c.text for c in row.cells]
        if is_title_block_row(texts):
            break
        if is_column_number_row(texts):
            continue

        c_pos = _cell(row, i_pos)
        c_name = _cell(row, i_name)
        c_mark = _cell(row, i_mark)
        c_unit = _cell(row, i_unit)
        c_qty = _cell(row, i_qty)

        raw_pos = _clean_text(c_pos.text)
        raw_name = _clean_text(c_name.text)
        raw_mark = _normalize_mark(c_mark.text)
        raw_unit = c_unit.text.strip()
        raw_qty = c_qty.text.strip()

        if not any((raw_pos, raw_name, raw_mark, raw_unit, raw_qty)):
            continue

        # Skip summary rows (Итого / Всего / В том числе / В т.ч.)
        if _is_summary_row(raw_name):
            last_item = None
            last_items = []
            continue

        norm_u = normalize_unit(raw_unit)
        valid_u = is_valid_unit(norm_u)
        qty_val = parse_qty(raw_qty)
        pairs = [(u, q) for u, q in expand_dual_values(raw_unit, raw_qty) if is_valid_unit(u)]
        if not valid_u and qty_val is None and not pairs and "|" in raw_qty:
            pipe_parts = [p.strip() for p in raw_qty.split("|") if p.strip()]
            if len(pipe_parts) >= 2:
                cand_u = normalize_unit(pipe_parts[0])
                cand_q = parse_qty(pipe_parts[1])
                if is_valid_unit(cand_u) and cand_q is not None:
                    norm_u = cand_u
                    valid_u = True
                    qty_val = cand_q
                    pairs = [(cand_u, cand_q)]

        # Exclude GOST section headings (empty pos always skipped even with stray unit/qty;
        # integer/alnum pos skipped unless row actually carries a valid unit + positive qty).
        if _is_section_heading_materials(
            raw_name,
            raw_pos,
            c_name.alignment,
            has_unit_and_qty=bool(pairs),
            has_mark=bool(raw_mark.strip()),
        ):
            last_item = None
            last_items = []
            continue
        if (
            not raw_pos
            and not raw_name
            and not valid_u
            and not pairs
            and raw_mark
            and _is_centered_mark_section_heading(raw_mark)
        ):
            last_item = None
            last_items = []
            continue

        # Extract leading X.Y position if CAD placed it inside the Наименование column
        pos = raw_pos
        name = raw_name
        if not pos or not _is_pos_like(pos):
            lead_pos, rest_name = _extract_leading_pos(name)
            if lead_pos:
                pos = lead_pos
                name = rest_name
        elif _is_pos_like(pos):
            # Also strip duplicate leading pos from name if present
            lead_pos, rest_name = _extract_leading_pos(name)
            if lead_pos == pos:
                name = rest_name

        has_pos = _is_pos_like(pos)
        # Guard against column-shifted NRR countable nouns (e.g. 'плита', 'блок', 'опора') breaking
        # unnumbered material continuations when no numeric quantity is present.
        if not has_pos and qty_val is None and not pairs and norm_u in _UNIT_COUNTABLE_NRR:
            valid_u = False

        # Case 1: New numbered item row
        if has_pos:
            pos_clean = pos.strip().rstrip(".)")
            if len(pairs) > 1:
                emitted_group: list[dict[str, Any]] = []
                for u, q in pairs:
                    item = {
                        "page": page_num,
                        "pos": pos_clean,
                        "name": name,
                        "mark": raw_mark,
                        "unit": u,
                        "qty": q,
                        "_src": [(page_num, table_file, r_idx, "primary")],
                    }
                    items.append(item)
                    emitted_group.append(item)
                last_items = emitted_group
                last_item = emitted_group[-1]
            else:
                u_val = pairs[0][0] if pairs else (norm_u if valid_u else "")
                q_val = pairs[0][1] if pairs else qty_val
                item = {
                    "page": page_num,
                    "pos": pos_clean,
                    "name": name,
                    "mark": raw_mark,
                    "unit": u_val,
                    "qty": q_val,
                    "_src": [(page_num, table_file, r_idx, "primary")],
                }
                items.append(item)
                last_item = item
                last_items = [item]
            continue

        # Case 2: Unnumbered continuation row (NO pos, NO valid unit, NO dual pairs)
        # Always merge into previous active item(s); ignore any stray duplicate qty!
        if not valid_u and not pairs:
            targets = last_items if last_items else ([last_item] if last_item is not None else [])
            for tgt in targets:
                if name:
                    tgt["name"] = f"{tgt['name']} {name}".strip()
                if raw_mark:
                    # Prefer keeping the primary mark first, append TU/standard info
                    tgt["mark"] = f"{tgt['mark']} {raw_mark}".strip() if tgt["mark"] else raw_mark
                _append_src_tag(tgt.setdefault("_src", []), page_num, table_file, r_idx, "context")
            continue

        # Case 3: Unnumbered row WITH valid unit / dual pairs
        # If preceding item is still pending (no unit yet, or unit-only with qty-only continuation), attach & merge
        if last_item is not None and (
            not last_item.get("unit")
            or (last_item.get("qty") is None and not name)
        ):
            if name:
                last_item["name"] = f"{last_item['name']} {name}".strip()
            if raw_mark:
                last_item["mark"] = f"{last_item['mark']} {raw_mark}".strip() if last_item["mark"] else raw_mark
            _append_src_tag(last_item.setdefault("_src", []), page_num, table_file, r_idx, "primary")
            if pairs:
                last_item["unit"] = pairs[0][0]
                last_item["qty"] = pairs[0][1]
                emitted_group = [last_item]
                for u, q in pairs[1:]:
                    extra = {
                        "page": last_item["page"],
                        "pos": last_item["pos"],
                        "name": last_item["name"],
                        "mark": last_item["mark"],
                        "unit": u,
                        "qty": q,
                        "_src": list(last_item.get("_src", [])),
                    }
                    items.append(extra)
                    emitted_group.append(extra)
                last_items = emitted_group
                last_item = emitted_group[-1]
            else:
                last_item["unit"] = norm_u
                if qty_val is not None:
                    last_item["qty"] = qty_val
                last_items = [last_item]
            continue

        # Otherwise emit as unnumbered material item(s) if it has a valid name & pairs
        if name and pairs:
            emitted_group = []
            for u, q in pairs:
                item = {
                    "page": page_num,
                    "pos": "",
                    "name": name,
                    "mark": raw_mark,
                    "unit": u,
                    "qty": q,
                    "_src": [(page_num, table_file, r_idx, "primary")],
                }
                items.append(item)
                emitted_group.append(item)
            last_items = emitted_group
            last_item = emitted_group[-1]
        elif name:
            item = {
                "page": page_num,
                "pos": "",
                "name": name,
                "mark": raw_mark,
                "unit": norm_u,
                "qty": qty_val,
                "_src": [(page_num, table_file, r_idx, "primary")],
            }
            items.append(item)
            last_item = item
            last_items = [item]

    # Finalize: keep only items with positive qty and non-empty name.
    # Return the trailing item so cross-page continuations can append to it
    # (and caller replaces previous page's final item if updated).
    out: list[dict[str, Any]] = []
    for it in items:
        if it.get("name") and it.get("unit") and it.get("qty") is not None and it["qty"] > 0:
            out.append({
                "page": it["page"],
                "pos": it["pos"],
                "name": _clean_text(it["name"]),
                "mark": _normalize_mark(it["mark"]),
                "unit": it["unit"],
                "qty": it["qty"],
            })
            if span_out is not None:
                span_out.append({"spans": _pack_source_spans(it.get("_src", []))})
    if return_group:
        return out, last_items
    return out, last_item


# ---------------------------------------------------------------------------
# Bill of Quantities (works) parser
# ---------------------------------------------------------------------------

def parse_works_table(
    rows: list[ParsedRow],
    page_num: int,
    col_roles: dict[str, int],
    header_rows: int,
    parent_work: str | None = None,
    in_required_materials: bool = False,
    carry_over_works: list[dict[str, Any]] | None = None,
    pending_parent_no_qty: bool = False,
    pending_dash_subitem: str | None = None,
    return_dash: bool = False,
    table_file: str = "",
    span_state: dict[str, Any] | None = None,
) -> tuple[Any, ...]:
    """Parse ВОР rows into works list, handling sub-items, dual values, and 'Потребное кол-во'."""
    i_num = col_roles.get("num", 0)
    i_name = col_roles.get("name", 1)
    i_unit = col_roles.get("unit", 2)
    i_qty = col_roles.get("qty", 3)

    def _cell(row: ParsedRow, idx: int) -> TableCell:
        if 0 <= idx < len(row.cells):
            return row.cells[idx]
        return TableCell("", 0.0, {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0})

    works: list[dict[str, Any]] = []
    last_emitted_refs: list[dict[str, Any]] = list(carry_over_works) if carry_over_works else []

    by_id: dict[int, list[tuple[int, str, int, str]]] | None = None
    if span_state is not None:
        by_id = span_state.setdefault("by_id", {})
        span_state.setdefault("parent", [])
        span_state.setdefault("dash", [])

    def _reset_spans() -> None:
        if span_state is not None:
            span_state["parent"] = []
            span_state["dash"] = []

    def _record_obj(obj: dict[str, Any], tags: list[tuple[int, str, int, str]]) -> None:
        if by_id is not None:
            by_id[id(obj)] = list(tags)

    for r_idx, row in enumerate(rows):
        if r_idx < header_rows:
            continue
        texts = [c.text for c in row.cells]
        if is_title_block_row(texts):
            break
        if is_column_number_row(texts):
            continue

        c_num = _cell(row, i_num)
        c_name = _cell(row, i_name)
        c_unit = _cell(row, i_unit)
        c_qty = _cell(row, i_qty)

        raw_num = _clean_text(c_num.text).rstrip(".)")
        raw_name = _clean_text(c_name.text)
        raw_unit = c_unit.text.strip()
        raw_qty = c_qty.text.strip()

        if not any((raw_num, raw_name, raw_unit, raw_qty)):
            continue

        num_is_valid = bool(re.fullmatch(r"\d+(?:\.\d+)*[а-яёa-z]?", raw_num, flags=re.IGNORECASE))
        is_dash, dash_body = _is_dash_prefixed(raw_name)
        pairs = [(u, q) for u, q in expand_dual_values(raw_unit, raw_qty) if is_valid_unit(u)]
        is_centered = _is_centered(c_name.alignment)

        # Enter "Потребное количество" materials block
        if _is_required_materials_header(raw_name):
            in_required_materials = True
            parent_work = None
            last_emitted_refs = []
            pending_parent_no_qty = False
            pending_dash_subitem = None
            _reset_spans()
            continue

        # Exit "Потребное количество" on new numbered item OR centered section header
        if in_required_materials:
            if num_is_valid:
                in_required_materials = False
            elif (
                not is_dash
                and not pairs
                and not raw_unit
                and not raw_qty
                and is_centered
                and len(re.findall(r"[А-Яа-яЁёA-Za-z]", raw_name)) >= 3
            ):
                in_required_materials = False
                parent_work = None
                last_emitted_refs = []
                pending_parent_no_qty = False
                pending_dash_subitem = None
                _reset_spans()
                continue
            else:
                continue

        # Skip summary rows (Итого / Всего / В том числе / В т.ч.)
        if _is_summary_row(raw_name):
            parent_work = None
            last_emitted_refs = []
            pending_parent_no_qty = False
            pending_dash_subitem = None
            _reset_spans()
            continue

        # Stray single-digit junk row (e.g. '0')
        if not num_is_valid and not pairs and re.fullmatch(r"[\d.,\-–—]+", raw_name):
            continue

        # Centered section header (no number, no qty, not dash-prefixed)
        if not num_is_valid and not is_dash and not pairs and not raw_unit and not raw_qty and is_centered:
            parent_work = None
            last_emitted_refs = []
            pending_parent_no_qty = False
            pending_dash_subitem = None
            _reset_spans()
            continue

        # Case 1: Dash-prefixed sub-item
        if is_dash and not num_is_valid:
            sub_name = _clean_text(dash_body)
            if parent_work:
                full_name = f"{parent_work} {sub_name}".strip()
            else:
                full_name = sub_name
            cur_tags: list[tuple[int, str, int, str]] = []
            if span_state is not None:
                if parent_work:
                    cur_tags.extend(span_state["parent"])
                _append_src_tag(cur_tags, page_num, table_file, r_idx, "primary")
            if pairs:
                last_emitted_refs = []
                for unit, qty in pairs:
                    obj = {"page": page_num, "name": full_name, "unit": unit, "qty": qty}
                    works.append(obj)
                    last_emitted_refs.append(obj)
                    _record_obj(obj, cur_tags)
                pending_parent_no_qty = False
                pending_dash_subitem = None
                if span_state is not None:
                    span_state["dash"] = []
            else:
                pending_dash_subitem = full_name
                last_emitted_refs = []
                if span_state is not None:
                    span_state["dash"] = cur_tags
            continue

        # Case 2: Numbered work item row
        if num_is_valid:
            clean_parent = raw_name.rstrip(":").strip()
            parent_work = clean_parent if clean_parent else None
            last_emitted_refs = []
            pending_dash_subitem = None
            if span_state is not None:
                span_state["parent"] = [(page_num, table_file, r_idx, "context")]
                span_state["dash"] = []
            if pairs:
                for unit, qty in pairs:
                    obj = {"page": page_num, "name": clean_parent, "unit": unit, "qty": qty}
                    works.append(obj)
                    last_emitted_refs.append(obj)
                    _record_obj(obj, [(page_num, table_file, r_idx, "primary")])
                pending_parent_no_qty = False
            else:
                pending_parent_no_qty = True
            continue

        # Case 3: Unnumbered non-dash row WITH qty/unit -> standalone work item (or continuation with qty)
        if pairs:
            cur_tags = []
            if pending_dash_subitem:
                full_name = _clean_text(f"{pending_dash_subitem} {raw_name}") if raw_name else pending_dash_subitem
                pending_dash_subitem = None
                pending_parent_no_qty = False
                if span_state is not None:
                    cur_tags.extend(span_state["dash"])
                    _append_src_tag(cur_tags, page_num, table_file, r_idx, "primary")
                    span_state["dash"] = []
            elif pending_parent_no_qty and parent_work:
                full_name = f"{parent_work} {raw_name}".strip() if raw_name else parent_work
                pending_parent_no_qty = False
                if span_state is not None:
                    cur_tags.extend(span_state["parent"])
                    _append_src_tag(cur_tags, page_num, table_file, r_idx, "primary")
            else:
                full_name = raw_name
                if raw_name:
                    parent_work = raw_name.rstrip(":").strip()
                    if span_state is not None:
                        span_state["parent"] = [(page_num, table_file, r_idx, "context")]
                if span_state is not None:
                    _append_src_tag(cur_tags, page_num, table_file, r_idx, "primary")
            last_emitted_refs = []
            for unit, qty in pairs:
                obj = {"page": page_num, "name": full_name, "unit": unit, "qty": qty}
                works.append(obj)
                last_emitted_refs.append(obj)
                _record_obj(obj, cur_tags)
            continue

        # Case 4: Unnumbered, non-dash, no qty -> wrapped continuation line!
        if raw_name:
            if pending_dash_subitem:
                pending_dash_subitem = _clean_text(f"{pending_dash_subitem} {raw_name}")
                if span_state is not None:
                    _append_src_tag(span_state["dash"], page_num, table_file, r_idx, "primary")
            elif last_emitted_refs:
                for obj in last_emitted_refs:
                    obj["name"] = _clean_text(f"{obj['name']} {raw_name}")
                    if by_id is not None:
                        _append_src_tag(by_id.setdefault(id(obj), []), page_num, table_file, r_idx, "context")
            elif pending_parent_no_qty and parent_work:
                parent_work = _clean_text(f"{parent_work} {raw_name}").rstrip(":").strip()
                if span_state is not None:
                    _append_src_tag(span_state["parent"], page_num, table_file, r_idx, "context")

    if return_dash:
        return works, parent_work, in_required_materials, last_emitted_refs, pending_parent_no_qty, pending_dash_subitem
    return works, parent_work, in_required_materials, last_emitted_refs, pending_parent_no_qty
