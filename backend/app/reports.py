"""Remuneration reports (PDF) → a draft of rows for the Add data form.

A report has 25–260 pages; the pay tables fill a handful. So:

    pages()   text of every page, table columns kept aligned (pypdf layout mode), running
              headers and footers removed
    select()  the chunks to read: one page is one chunk, scored by the words of a pay table,
              best pages first up to MAX_CHARS
    read()    one LLM call over those pages: every line of each executive's granted-and-owed
              table *as printed* (label, fiscal year, prior year, kind of pay), plus the grant
              value of the long-term award and the pension cost. The LLM copies; it never adds.
              Where the PDF's text garbles digits, the pages go to the model as images.
    grants()  where the pay tables gave no grant value of the long-term award, one more call
              over the pages with the grant tables
    draft()   Python parses the numbers, converts them to k€, sums the lines by kind into the
              panel's components (KINDS), checks them against the table's own total, counts
              days in office, adds the firm-year if missing and runs the Add data checks.
              Nothing is saved: the dashboard shows the draft.

    uv run python -m app.reports data/raw/2025/reports --index DAX    draft every PDF there
        prints, per report, what would be added and what to check; the prior-year columns are
        scored against the panel (reading accuracy). --images reads the pages as images,
        --save saves every draft without errors.

The model's reading of a PDF is kept in data/cache/reports (by file, model and prompts): the same
report uploaded again or converted again after a code change costs no LLM call.

Docs: docs/assistant.md, "How a report is read".
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import logging
import re
import struct
import threading
import zlib
from collections import Counter
from itertools import combinations
from pathlib import Path

import pypdfium2
from pypdf import PdfReader

from . import assistant, entry, panel, reference

logging.getLogger("pypdf").setLevel(logging.ERROR)  # font warnings on nearly every page

MAX_CHARS = 40_000   # page text sent to the LLM, whitespace runs counted once (~15k tokens)
MIN_SCORE = 0.35     # pages below this share of the best page's score are not read
TIMEOUT = 900        # seconds without a byte from the LLM before giving up
LLM_SLOTS = threading.BoundedSemaphore(3)  # Morpheus times out with more parallel requests
DPI = 110            # page images for the model: table digits stay legible
GARBLED = 10         # "2%25" for 2025 this often in the chosen pages: digits unreadable as text
                     # (a few come from a share merged with the next column: "300%5.501.250")
READABLE = 10        # a best page scoring less has no readable pay words: the text is scrambled
TOLERANCE = 0.02     # lines may differ from the table's total by 2 % (at least 3 k€: rounding)
EXACT = 0.002        # ... but a set of lines that adds up to 0.2 % is preferred
GRANT_TO_FIXED = (0.2, 6)  # a long-term grant is 0.2–6 times the base salary (DSW 2022–24: 99 %)

# What a page with a per-executive pay table says: (weight, pattern), counted up to 3 times.
TERMS = [
    (5, r"gewährte\s+und\s+geschuldete|granted\s+and\s+owed|awarded\s+and\s+due|granted\s+and\s+due"),
    (3, r"festvergütung|grundvergütung|grundgehalt|fixvergütung|base\s+salary|fixed\s+(?:salary|remuneration|pay)"),
    (2, r"nebenleistung|fringe\s+benefit|ancillary\s+benefit|benefits\s+in\s+kind"),
    (2, r"short[- ]term[- ]incentive|\bsti\b|einjährige|one[- ]year\s+variable|annual\s+bonus|tantieme"),
    (2, r"long[- ]term[- ]incentive|\blti\b|mehrjährige|multi[- ]year|performance\s+share|zuteilung|allocat"),
    (2, r"versorgung|dienstzeitaufwand|service\s+cost|pension"),
    (2, r"tsd\.?\s*€|tausend\s*€|t€|teur|k€|€\s*(?:thousand|k)\b|eur\s*(?:thousand|k)\b"),
    (2, r"vorsitzende[rn]?\s+des\s+vorstands|vorstandsvorsitzende|mitglied\s+des\s+vorstands|"
        r"chief\s+(?:executive|financial)|member\s+of\s+the\s+(?:executive|management)\s+board"),
    (-4, r"sitzungsgeld|attendance\s+fee|aufsichtsratsmitglied|supervisory\s+board\s+member|ausschussvorsitz"),
]

# What a page with the grant values of the long-term award says (the second, smaller read).
GRANT_TERMS = [
    (5, r"zuteilungswert|zuteilungsbetrag|zielbetrag|beizulegende[rn]?\s+zeitwert|fair\s+value|"
        r"grant\s+value|value\s+at\s+grant|target\s+amount|allocation\s+value"),
    (5, r"zielvergütung|vertragliche\s+vergütung|target\s+(?:remuneration|compensation)"),
    (3, r"zugeteilt|zuteilung|gewährt\w*\s+(?:im|in)|granted\s+in|allocated|allotted"),
    (2, r"performance\s+share|\blti\b|long[- ]term[- ]incentive|aktienzusage|restricted\s+stock|"
        r"share\s+units?|\bpsu\b|\brsu\b|tranche"),
    (1, r"vorstand|executive\s+board|management\s+board"),
    (-4, r"sitzungsgeld|attendance\s+fee|aufsichtsratsmitglied|supervisory\s+board\s+member|ausschussvorsitz"),
]

# Kind of a table line → panel component, as in the panel's 2022–2024 rows (DSW study):
# pension items shown inside the §162 table count as `other`; `sti` is the cash part of the
# year's bonus, its deferred parts are multi-year pay (DHL 2024: 609 k€ each); and `lti` is the
# long-term award *granted* in the year, not the tranche that vested (BASF 2024: CEO 2,697 k€
# granted vs. 1,609 k€ owed). So `lti` comes from the grant value; vested tranches are kept as
# `lti_owed` and stand in only where a report gives no grant value.
KINDS = {"fixed": "fixed", "fringe": "other", "pension": "other", "sti": "sti",
         "sti_deferred": "mti", "mti": "mti", "lti": "lti_owed", "one_time": "one_time"}
COLUMNS = [*panel.COMPONENTS, "pension", "one_time"]  # what a row of the Add data form holds
CACHE = panel.ROOT / "data" / "cache" / "reports"     # the model's readings (see cache())

PROMPT = """You read the remuneration report (Vergütungsbericht) of a listed company and copy
the management board's pay into JSON. You copy; you never add, convert or estimate. The pages
below are the ones with the pay tables, each marked [page n].

Reply with only this JSON:
{{"company": the company; if it is one of these, use this spelling: {firms},
  "fiscal_year": the year the report's fiscal year ends,
  "fiscal_year_end": "YYYY-MM-DD",
  "unit": unit of the granted-and-owed tables ("€", "T€", "Mio. €"),
  "executives": [one object per management-board member with pay in the fiscal year:
    {{"first_name": "", "last_name": "" (no Dr., Prof.), "title": role as printed,
      "role": "CEO" (chair or co-chair of the board) | "CFO" (finance) | "Member",
      "female": true | false | null (only if the report shows it: Frau/Herr, she/he),
      "joined": "YYYY-MM-DD" if they joined the board during the fiscal year, else null,
      "left": "YYYY-MM-DD" if they left the board during the fiscal year, else null,
      "page": n of the [page n] mark above their granted-and-owed table (not a page number
        printed in the report),
      "lines": every line of their granted-and-owed table with an amount, top to bottom, each
        [label as printed, amount of the fiscal year, amount of the prior year, kind],
      "lti_granted": [fiscal year, prior year]: value of the long-term or share-based award
        granted in that year, from the grant or target table (Zuteilungswert, Zielbetrag,
        fair value at grant); null where the report does not give it,
      "pension_cost": [fiscal year, prior year]: pension service cost (Dienstzeitaufwand) or
        contribution shown outside the granted-and-owed table; null where not given}}],
  "notes": [anything unclear, one short sentence each]}}

Amounts are strings exactly as printed ("1.200", "–255", "0,5"), "0" for a dash, null for an
empty cell: never move a number from another column into an empty cell. Leave out footnote
marks. Write the unit after a number that is not in the table unit ("4.440.000 €").
The kind of a line is one of:
- "fixed": base salary (Festvergütung, Grundvergütung, Jahresgrundgehalt)
- "fringe": fringe benefits (Nebenleistungen) and other fixed pay (Sonstige Leistungen,
  currency adjustments)
- "pension": pension allowance, contribution or service cost (Versorgungsentgelt,
  Altersversorgungsbeitrag, Dienstzeitaufwand)
- "sti": the part of the one-year variable pay (STI, Tantieme, Jahresbonus, Performance
  Bonus) paid in cash for the year (Sofortbetrag, Baranteil, Non-Deferral)
- "sti_deferred": the parts of the one-year variable pay deferred into shares or later years
  (Deferral, Aktien-Deferral, Restricted Stock), also when the table lists them as long-term pay
- "mti": multi-year variable pay in cash that is not share-based
- "lti": share-based or long-term incentive pay (performance shares, LTI tranches)
- "one_time": severance (Abfindung), sign-on, compensation for forfeited pay
  (Ausgleichszahlung), non-compete compensation
- "total": the total of granted and owed pay (Gesamtvergütung i. S. v. § 162 AktG)
- "subtotal": every other line that sums other lines (Summe …), a heading whose amount is the
  sum of the items listed under it, and totals that add pension or other items to the § 162
  total

Take the granted-and-owed ("gewährte und geschuldete") columns, not the target ("Ziel",
"vertraglich") columns. Tables often show two people side by side, each with columns for the
fiscal year, its share in %, the prior year and its share: find the person's name above the
columns, take their own absolute columns and never a % column. Include members who left
during the fiscal year, not those who left before it.
"""


# --------------------------------------------------------------------------- reading


def pages(data: bytes) -> list[str]:
    """Text of every page. Layout mode keeps a table's columns aligned, so the LLM can tell the
    fiscal year's column from the prior year's or the target's; some PDFs give no layout text
    (RWE, Henkel 2025), then the plain text is used."""
    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        text = page.extract_text(extraction_mode="layout")
        out.append(text if text.strip() else page.extract_text())
    # running headers and footers (on more than half the pages) make every page look alike
    seen = Counter(line.strip() for t in out for line in set(t.splitlines()) if line.strip())
    boiler = {line for line, n in seen.items() if n > len(out) / 2} if len(out) >= 6 else set()
    return [tidy("\n".join(line for line in t.splitlines() if line.strip() not in boiler)) for t in out]


def tidy(text: str) -> str:
    """Trailing blanks, empty lines and the common indent removed; glyph names of fonts without
    a Unicode map ('/uni0056', GEA 2025) decoded."""
    text = re.sub(r"/uni([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), text)
    lines = [re.sub(r" {100,}", " " * 100, line.rstrip()) for line in text.splitlines() if line.strip()]
    indent = min((len(line) - len(line.lstrip()) for line in lines), default=0)
    return "\n".join(line[indent:] for line in lines)


def score(text: str, terms: list = TERMS) -> float:
    low = text.lower()
    words = sum(w * min(len(re.findall(p, low)), 3) for w, p in terms)
    return words + min(len(re.findall(r"\d[\d.,]*", text)) / 25, 4)  # tables are dense in numbers


def size(text: str) -> int:
    return len(re.sub(r"\s+", " ", text))


def select(texts: list[str], budget: int = MAX_CHARS, terms: list = TERMS) -> list[int]:
    """Indexes of the pages to read, in page order: the best-scoring ones until the budget."""
    scores = [score(t, terms) for t in texts]
    best = max(scores, default=0)
    chosen, used = [], 0
    for i in sorted(range(len(texts)), key=lambda i: -scores[i]):
        if scores[i] < MIN_SCORE * best:
            break
        if used + size(texts[i]) <= budget:
            chosen.append(i)
            used += size(texts[i])
    for i in range(1, len(texts) - 1):  # a table runs over three pages (Henkel 2025 p. 13-15)
        if {i - 1, i + 1} <= set(chosen) and i not in chosen and used + size(texts[i]) <= budget:
            chosen.append(i)
            used += size(texts[i])
    return sorted(chosen)


def png(data: bytes, i: int) -> bytes:
    """Page `i` as a grayscale PNG, written with the standard library (no imaging package)."""
    bmp = pypdfium2.PdfDocument(data)[i].render(scale=DPI / 72, grayscale=True)
    w, h, stride, raw = bmp.width, bmp.height, bmp.stride, bytes(bmp.buffer)
    rows = b"".join(b"\x00" + raw[y * stride:y * stride + w] for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


GLYPH = re.compile(r"\d%\d|/(?:zero|one|two|three|four|five|six|seven|eight|nine)\.\w")


def garbled(texts: list[str], chosen: list[int]) -> bool:
    """Digits of a font without a usable Unicode map come out as other characters or glyph
    names ('2%25' or '/two.tf%/two.tf' for 2025: E.ON and Vonovia 2025; a % between two digits
    never occurs in a printed number), or every letter does ('R_lasnoha' for Vergütung,
    Beiersdorf 2025: no page has the words of a pay table)."""
    return (sum(len(GLYPH.findall(texts[i])) for i in chosen) >= GARBLED
            or max((score(texts[i]) for i in chosen), default=0) < READABLE)


def read(data: bytes, texts: list[str], chosen: list[int], model: str, images: bool = False) -> dict:
    """The model's reading of the chosen pages: as text, or as images where the text garbles
    digits (or when asked). Returned with the model and how the pages were sent."""
    images = images or garbled(texts, chosen)
    got = ask(texts, chosen, model, [png(data, i) for i in chosen] if images else None)
    return {**got, "model": model, "images": images, "pages": [i + 1 for i in chosen]}


def ask(texts: list[str], chosen: list[int], model: str, images: list[bytes] | None = None,
        task: str = "", system: str | None = None) -> dict:
    """One LLM call over the chosen pages (and a `task` after them) with the transcription
    prompt or another `system` prompt; returns the parsed JSON, with one retry if it is not JSON."""
    provider, _, name = model.partition(":")
    prompt = system or PROMPT.format(firms=", ".join(sorted(panel.get_panel().firms["name"])))
    if images:
        body: str | list = [part for i, img in zip(chosen, images) for part in (
            {"type": "text", "text": f"[page {i + 1}]"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(img).decode()}})]
        body += [{"type": "text", "text": task}] if task else []
    else:
        body = "\n\n".join(f"[page {i + 1}]\n{texts[i]}" for i in chosen) + (f"\n\n{task}" if task else "")
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": body}]
    opts = assistant.options(provider, name)
    opts["max_completion_tokens" if "max_completion_tokens" in opts else "max_tokens"] = 16000
    llm = assistant.client(provider).with_options(timeout=TIMEOUT, max_retries=0)
    for _ in range(2):
        # Streamed: Morpheus' gateway ends a request after ~5 minutes without bytes (504)
        with LLM_SLOTS:
            text = "".join(c.choices[0].delta.content or "" for c in llm.chat.completions.create(
                model=name, messages=messages, stream=True, **opts) if c.choices)
        text = text.rpartition("</think>")[2]
        try:
            return json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        except (AttributeError, json.JSONDecodeError) as e:
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That was not valid JSON ({e}). Reply with only the JSON."}]
    raise ValueError("The model did not return the JSON the extraction asks for.")


# --------------------------------------------------------------------------- converting


UNIT = re.compile(r"mio|million|mn\b|t€|tsd|tausend|teur|thousand|k€|€|eur", re.I)


def factor(unit: str) -> float:
    """k€ per unit of the report."""
    u = unit.lower()
    if re.search(r"mio|million|mn\b", u):
        return 1000
    if re.search(r"t€|tsd|tausend|teur|thousand|k€|(?:€|eur)\s*[kt]\b|^k$", u):
        return 1
    if re.search(r"€|eur", u):
        return 0.001
    raise ValueError(f"Unknown unit '{unit}'")


def number(digits: str) -> float:
    """'1.234,5', '1,234.5', '2.925.000', '1 674', '0,5' → a float. Both marks: the last is the
    decimal mark. One mark used twice, or followed by exactly three digits, groups thousands
    (T€ tables have no third decimal); otherwise it is the decimal mark. So German and English
    notation need no guess (the LLM's guess was wrong for most German reports)."""
    d = re.sub(r"[\s'  ]", "", digits).strip(".,")
    marks = [c for c in d if c in ".,"]
    if len(set(marks)) == 2:
        decimal = marks[-1]
    elif len(marks) > 1 or re.search(r"[.,]\d{3}$", d):
        decimal = None
    else:
        decimal = marks[0] if marks else None
    whole, _, frac = d.rpartition(decimal) if decimal else (d, "", "")
    return float(re.sub(r"[.,]", "", whole) + ("." + frac if decimal else ""))


SIGNED = re.compile(r"(\(?)\s*([-–—−]?)\s*(\d(?:[\d.,']|[   ](?=\d{3}(?!\d)))*)")


def amount(value: object, unit: str) -> float | None:
    """An amount as the LLM copied it in k€: "26 + 1.528" is summed, "–255" and "(255)" are
    negative, a dash alone is 0, a unit after the number ("4.440.000 €") overrides `unit`,
    footnote marks ("1.683a") are ignored; "n. a." and shares ("31,6 %") are not amounts."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(value * factor(unit), 1)
    text = str(value or "")
    found = SIGNED.findall(text)
    if not found:
        return 0.0 if text.strip() and set(text.strip()) <= set("-–—−") else None
    if "%" in text:
        return None
    rest = re.sub(r"[\d.,'\s+()\-–—−]", "", text)  # a unit, a footnote mark or nothing
    k = factor(rest if UNIT.search(rest) else unit)
    return round(k * sum((-1 if paren or sign else 1) * number(digits)
                         for paren, sign, digits in found), 1)


def pick(pair: object, col: int) -> object:
    """Element `col` (0: fiscal year, 1: prior year) of a [fiscal year, prior year] pair."""
    return pair[col] if isinstance(pair, list) and len(pair) > col else pair if col == 0 else None


def close(a: float, b: float, share: float = TOLERANCE) -> bool:
    return abs(a - b) <= max(share * abs(b), 3)


def heading(values: list[tuple[str, float]], i: int) -> bool:
    """Line i carries the sum of the lines right below it (a heading over its items)."""
    total, v = 0.0, values[i][1]
    for _, below in values[i + 1:]:
        total += below
        if v and close(total, v):
            return True
        if abs(total) > abs(v) + 3:
            return False
    return False


def fit(values: list[tuple[str, float]], total: float) -> set[int] | None:
    """Lines that are not part of the §162 total: headings that carry the sum of their items
    (DHL, Deutsche Börse 2025), pension shown below the total (BASF) and deductions the total
    leaves out (Volkswagen 2025). The smallest set of such lines whose removal makes the rest
    add up to the printed total, exactly if any set does; None if no set does."""
    full = sum(v for _, v in values)
    candidates = [i for i, (kind, v) in enumerate(values)
                  if kind == "pension" or v < 0 or heading(values, i)][:10]
    for share in (EXACT, TOLERANCE):
        if close(full, total, share):
            return set()
        for r in range(1, min(len(candidates), 4) + 1):
            for drop in combinations(candidates, r):
                if close(full - sum(values[j][1] for j in drop), total, share):
                    return set(drop)
    return None


def plausible(granted: float | None, fixed: float) -> float | None:
    """A grant value in k€ that fits the base salary (GRANT_TO_FIXED). One 1,000 times too big
    was printed in € and read in the table's T€ (Deutsche Bank 2025); one that fits neither way
    is a number of shares (Commerzbank, Fresenius Medical Care 2025) and is dropped."""
    if not granted or fixed <= 0:
        return granted
    lo, hi = GRANT_TO_FIXED
    return next((v for v in (granted, granted / 1000) if lo <= v / fixed <= hi), None)


def components(x: dict, col: int, unit: str) -> dict | None:
    """One executive's year in k€ (col 0: fiscal year, 1: prior year): the panel's components,
    the report's §162 total and the sum of the lines read. None if no line has an amount."""
    values, totals = [], []
    for line in x.get("lines") or []:
        if not (isinstance(line, list) and len(line) >= 4):
            continue
        v = amount(line[1 + col], unit)
        if v is None:
            continue
        if line[3] == "total":
            totals.append(v)
        elif kind := line[3] if line[3] in KINDS else next(
                (k for k in KINDS if str(line[3]).startswith(k)), None):
            values.append((kind, v))  # "lti_deferred" (Telekom 2025) is an lti line
    if not values and not totals:
        return None
    # the §162 total: the first total line the lines add up to, else the first one
    total, outside = next(((t, o) for t in totals if (o := fit(values, t)) is not None),
                          (totals[0] if totals else None, set()))
    k: Counter = Counter()  # by panel component; pension below the total kept apart
    for i, (kind, v) in enumerate(values):
        if i not in outside:
            k[KINDS[kind]] += v
        elif kind == "pension":
            k["below"] += v
    granted = plausible(amount(pick(x.get("lti_granted"), col), unit), k["fixed"])
    cost = amount(pick(x.get("pension_cost"), col), unit)
    return {"fixed": k["fixed"], "other": k["other"], "sti": k["sti"], "mti": k["mti"],
            "lti": granted if granted is not None else k["lti_owed"],
            "pension": cost if cost is not None else k["below"] or None, "one_time": k["one_time"],
            "lti_owed": k["lti_owed"], "lti_granted": granted, "total_owed": total,
            "lines": round(sum(v for c, v in k.items() if c != "below"), 1)}


def sizing(got: dict) -> str:
    """The table unit. A base salary is 300–5,000 k€, so the printed base salaries say whether
    the table is in €, T€ or Mio. €; the model's word for the unit is used only if it agrees."""
    fixed = sorted(v for x in got.get("executives") or [] for line in x.get("lines") or []
                   if isinstance(line, list) and len(line) >= 4 and line[3] == "fixed"
                   and (v := amount(line[1], "T€")) and v > 0)
    said = str(got.get("unit") or "")
    if not fixed:
        return said if UNIT.search(said) else "T€"
    m = fixed[len(fixed) // 2]
    unit = "€" if m > 20_000 else "Mio. €" if m < 20 else "T€"
    return said if UNIT.search(said) and factor(said) == factor(unit) else unit


def date(text: object) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def days(joined: object, left: object, fy_end: dt.date) -> int:
    """Days on the board within the fiscal year that ends on `fy_end` (a month's last day)."""
    start = dt.date(fy_end.year - (fy_end.month < 12), fy_end.month % 12 + 1, 1)
    a, b = max(start, date(joined) or start), min(fy_end, date(left) or fy_end)
    return max((b - a).days + 1, 0)


# --------------------------------------------------------------------------- drafting


def person(firm_id: str, last_name: str) -> dict:
    """Gender, nationality, birth year and role from the executive's latest year in the panel."""
    e = panel.get_panel().execs
    e = e[(e["firm_id"] == firm_id) & (e["last_name"].map(panel.norm) == panel.norm(last_name))]
    if e.empty:
        return {}
    last = e.sort_values("year").iloc[-1]
    return {"role": last["role"], **{k: ("yes" if last[k] else "no") if k != "birth_year" else f"{last[k]:.0f}"
                                     for k in ("female", "german", "birth_year") if last[k] == last[k]}}  # skip NaN


REPAIR = """Only {name}: the lines you read for the fiscal year add up to {lines:,.0f} k€, but their
table's total line says {total:,.0f} k€. Read {name}'s granted-and-owed table again, in their own
columns only. Reply with only {{"lines": [...], "lti_granted": [...], "pension_cost": [...]}} in
the form above."""


DEPUTY = re.compile(r"stellv|deputy|vice", re.I)  # in a title: deputy chair, read as CEO or CFO
FINANCE = re.compile(r"finanz|finance\b|chief financial|\bcfo\b", re.I)  # not "Anti-Financial Crime"


def read_on(page: object, chosen: list[int]) -> bool:
    """Whether `page` (a [page n] mark, from 1) is one of the chosen pages (indexes from 0)."""
    return isinstance(page, int) and page - 1 in chosen


def repair(data: bytes, texts: list[str], chosen: list[int], x: dict, model: str, images: bool,
           unit: str) -> bool:
    """Read one executive's table again when its lines miss the printed total; keep the new
    reading only if it adds up. Returns whether it does now."""
    pay = components(x, 0, unit)
    if pay is None or pay["total_owed"] is None or close(pay["lines"], pay["total_owed"]) \
            or x.get("read_again"):
        return False
    x["read_again"] = True  # once, also when the cached reading is converted again
    page = x.get("page")  # its page and the next (a table may run on), else all pages read
    near = [i for i in (page - 1, page) if i < len(texts)] if read_on(page, chosen) else chosen
    name = f"{x.get('first_name', '')} {x.get('last_name', '')}".strip()
    try:
        new = ask(texts, near, model, [png(data, i) for i in near] if images else None,
                  REPAIR.format(name=name, lines=pay["lines"], total=pay["total_owed"]))
    except Exception:  # the first reading stays, with its warning
        return False
    trial = {**x, "lines": new.get("lines") or x.get("lines")}
    for k in ("lti_granted", "pension_cost"):  # a value read the first time stays
        if pick(x.get(k), 0) is None and pick(new.get(k), 0) is not None:
            trial[k] = new[k]
    fixed = components(trial, 0, unit)
    if fixed is None or fixed["total_owed"] is None or not close(fixed["lines"], fixed["total_owed"]):
        return False
    x.update(trial)
    return True


GRANTS = """You read the remuneration report of a listed company. For each of these
management-board members: {names}, copy the value of the long-term or share-based award (LTI,
performance shares, share units, share-based tranches) GRANTED in fiscal year {year} and in
{prior}: its grant or target value in money (Zuteilungswert, Zielbetrag, beizulegender Zeitwert
zum Zuteilungszeitpunkt, fair value at grant), also from a table of target or contractual pay
(Zielvergütung, vertragliche Vergütung). Not an amount paid out or vested in that year,
not a number of shares, not the cap (Maximum). The pages below are marked [page n].

Reply with only this JSON:
{{"grants": [{{"last_name": "", "fiscal_year": value granted in {year}, "prior_year": value
granted in {prior}, "page": page of the value}}]}}

Values as printed, each with its unit ("1.450.000 €", "2.697 T€"); parts of one year's award
joined with " + " ("1.200 T€ + 300 T€"); null where these pages do not give it. You copy; you
never compute or estimate.
"""


def grants(data: bytes, texts: list[str], got: dict, model: str, year: int) -> list[str]:
    """Where the pay tables gave no grant value of the long-term award, one more call over the
    pages with the grant tables (scored by GRANT_TERMS) fills it in. Once per reading
    (`grants_read`); returns who got a value."""
    missing = [x for x in got.get("executives") or []
               if any(pick(x.get("lti_granted"), c) is None for c in (0, 1))]
    if got.get("grants_read") or not missing:
        return []
    got["grants_read"] = True
    chosen = select(texts, MAX_CHARS // 2, GRANT_TERMS)
    names = ", ".join(f"{x.get('first_name', '')} {x.get('last_name', '')}".strip() for x in missing)
    try:
        new = ask(texts, chosen, model, [png(data, i) for i in chosen] if got.get("images") else None,
                  system=GRANTS.format(names=names, year=year, prior=year - 1))
    except Exception:  # the pay tables' reading stays, with the warning about grant values
        return []
    by = {panel.norm(str(g.get("last_name") or "")): g for g in new.get("grants") or []
          if isinstance(g, dict)}
    filled = []
    for x in missing:
        g = by.get(panel.norm(str(x.get("last_name") or "")))
        if not g:
            continue
        old = [pick(x.get("lti_granted"), c) for c in (0, 1)]
        pair = [old[c] if old[c] is not None else g.get(k)
                for c, k in ((0, "fiscal_year"), (1, "prior_year"))]
        if pair != old:
            x["lti_granted"], x["grant_page"] = pair, g.get("page")
            filled.append(f"{x.get('first_name', '')} {x.get('last_name', '')}".strip())
    return filled


def cache(data: bytes, model: str) -> Path:
    """Where the model's reading of a PDF is kept: by the file's bytes, the model and the prompts,
    so a changed prompt reads again."""
    key = hashlib.sha256(data + f"{model}{PROMPT}{GRANTS}{REPAIR}".encode()).hexdigest()[:20]
    return CACHE / f"{key}.json"


def draft(name: str, data: bytes, model: str | None = None, index: str | None = None,
          images: bool = False) -> dict:
    """Rows for the Add data form from one report: its executives and, if the panel has none,
    its firm-year. Returns the changes, their checks, notes for the reader, the prior-year rows
    (for the accuracy check) and what the model read (`read`). A report read before with the
    same model is not sent to the LLM again (cache())."""
    texts = pages(data)
    model = model or next(m["id"] for m in assistant.models() if m["default"])
    path = cache(data, model)
    again = path.exists()
    got = json.loads(path.read_text()) if again else read(data, texts, select(texts), model, images)
    chosen = [i - 1 for i in got["pages"]]
    if not str(got.get("fiscal_year") or "").isdigit():
        raise ValueError("The document gives no fiscal year with board pay: is it a remuneration report?")
    year, unit = int(got["fiscal_year"]), sizing(got)
    fy_end = date(got.get("fiscal_year_end")) or dt.date(year, 12, 31)
    firm = str(got.get("company") or Path(name).stem)
    firm = reference.aliases().get(firm, firm)
    firm_id = panel.slug(firm)
    p = panel.get_panel()
    notes: list[dict] = []

    def note(level: str, message: str) -> None:  # shown above the draft like a row's findings
        notes.append({"level": level, "field": None, "message": message})

    def where(x: dict) -> str:  # the model sometimes gives the page number printed in the report
        return f"p. {x['page']}" if read_on(x.get("page"), chosen) else "the pages read"

    note("info", f"Read pages {', '.join(str(i + 1) for i in chosen)} of {len(texts)} with {model}"
                 + (" as images (the PDF's text garbles digits)" if got.get("images") else "")
                 + f"; amounts in {unit}, converted to k€."
                 + (" This file was read before: that reading is reused." if again else ""))
    if firm_id not in set(p.firms["firm_id"]):
        note("warning", f"'{firm}' is not in the panel yet: it is added as a new company. If it is "
                        "a known one under another name, add a firm alias first.")

    if filled := grants(data, texts, got, model, year):
        note("info", f"Grant value of the long-term award read from the grant tables for "
                     f"{', '.join(filled)}.")
    repaired = [f"{x.get('first_name', '')} {x.get('last_name', '')}".strip()
                for x in got.get("executives") or []
                if repair(data, texts, chosen, x, model, bool(got.get("images")), unit)]
    if repaired:
        note("info", f"Read again because the first reading missed the report's total, now adding "
                     f"up: {', '.join(repaired)}.")
    execs, prior, owed_only, gone, kept, start = [], [], [], [], [], []
    for x in got.get("executives") or []:
        label = f"{x.get('first_name', '')} {x.get('last_name', '')}".strip()
        n_days = days(x.get("joined"), x.get("left"), fy_end)
        pay = components(x, 0, unit)
        # no base salary and no change on the board: a former member paid for earlier years (RWE 2025)
        if not n_days or pay is None or not (pay["fixed"] or x.get("joined") or x.get("left")):
            gone.append(label)
            continue
        if pay["lti_granted"] is None:
            owed_only.append(label)
        if pay["total_owed"] is not None and not close(pay["lines"], pay["total_owed"]):
            note("warning", f"{label}: the lines read add up to {pay['lines']:,.0f} k€, the report's "
                            f"total is {pay['total_owed']:,.0f} k€. Check the row against {where(x)}.")
        known = person(firm_id, x.get("last_name", ""))
        if x.get("joined") and not known and n_days == days(None, None, fy_end):
            start.append(label)  # Brenntag 2025: joined in April and September, read as 1 January
        said, title = x.get("role"), str(x.get("title"))
        if DEPUTY.search(title) and not FINANCE.search(title):
            said = "Member"  # a deputy chair is neither (Merck, Commerzbank, Porsche AG 2025)
        elif said == "Member" and FINANCE.search(title):
            said = "CFO"     # "Group Finance and Controlling" (Continental 2025)
        role = said if said in ("CEO", "CFO") else known.get("role", "Member")
        if role != "Member" and said not in ("CEO", "CFO"):
            kept.append(f"{label} ({role})")  # tables often say only "member of the board"
        row = {"firm": firm, "year": str(year), "first_name": x.get("first_name", ""),
               "last_name": x.get("last_name", ""), "role": role, "days": str(n_days),
               **{k: "" if pay[k] is None else f"{pay[k]:g}" for k in COLUMNS},
               **{k: v for k, v in known.items() if k != "role"},
               "source": f"{name}, {where(x)}"}
        if x.get("female") is not None and "female" not in row:
            row["female"] = "yes" if x["female"] else "no"
        execs.append(row)
        if (before := components(x, 1, unit)) is not None:
            prior.append({**row, "year": year - 1, **before})
    if gone:
        note("info", f"Not added, no board pay in {year} (a former member, left before the year or "
                     f"no table): {', '.join(gone)}.")
    if start:
        note("warning", f"New to the panel and counted as on the board all of {year}: "
                        f"{', '.join(start)}. Check their start date against the report.")
    if kept:
        note("info", f"Role from the panel's last year, as the report names no role: {', '.join(kept)}.")
    if not got.get("images"):  # a name the text does not contain was not read but made up
        seen = panel.norm(" ".join(texts))
        unseen = [f"{r['first_name']} {r['last_name']}".strip() for r in execs
                  if panel.norm(r["last_name"]) not in seen]
        if unseen:
            note("warning", f"Not in the report's text: {', '.join(unseen)}. The model may have "
                            "made these rows up: check them against the PDF.")
    if owed_only:
        note("warning", f"No grant value of the long-term award found (or none that fits the base "
                        f"salary) for {', '.join(owed_only)}: their share-based pay is the "
                        "granted-and-owed amount instead.")

    changes = [{"table": "execs", "rows": execs}]
    known = ((p.firm_years["firm_id"] == firm_id) & (p.firm_years["year"] == year)).any()
    if not known:
        last = p.firm_years[p.firm_years["firm_id"] == firm_id].sort_values("year")
        listed = index or (last["index"].iloc[-1] if len(last) and isinstance(last["index"].iloc[-1], str) else "")
        if listed and not index:
            note("info", f"Index {listed} taken from {int(last['year'].iloc[-1])}: check that the "
                         f"firm was still listed there in {year}.")
        changes.insert(0, {"table": "firm_years", "rows": [
            {"firm": firm, "year": str(year), "index": listed, "source": name}]})
    for n in got.get("notes") or []:
        note("info", f"The model: {n}")
    parsed = [(entry.table(c["table"]), c["rows"]) for c in changes]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(got, ensure_ascii=False, indent=1))  # with re-reads and grant values
    return {"changes": changes, "checks": entry.validate(parsed), "notes": notes,
            "pages": [i + 1 for i in chosen], "model": model, "prior": prior, "read": got}


# --------------------------------------------------------------------------- batch


def compare(prior_rows: list[dict]):
    """Prior-year values read from the reports against the panel's rows for the same people:
    the share of each component within 1 %, and the matched rows."""
    import pandas as pd

    e = panel.get_panel().execs
    got = pd.DataFrame(prior_rows)
    got["firm_id"] = got["firm"].map(lambda f: panel.slug(reference.aliases().get(f, f)))
    got["key"] = got["last_name"].map(panel.norm)
    m = got.merge(e.assign(key=e["last_name"].map(panel.norm)), on=["firm_id", "year", "key"],
                  suffixes=("", "_panel"))
    rows = []
    for col in COLUMNS:
        a, b = pd.to_numeric(m[col], errors="coerce"), m[f"{col}_panel"]
        both = a.notna() & b.notna()
        hit = ((a - b).abs() <= 0.01 * b.abs().clip(lower=1)) & both
        rows.append({"component": col, "pairs": int(both.sum()),
                     "within_1pct": round(float(hit.sum() / max(both.sum(), 1)), 3),
                     "not_read": int((a.isna() & b.notna()).sum())})
    return pd.DataFrame(rows), m


def main() -> None:
    import argparse
    from concurrent.futures import ThreadPoolExecutor

    ap = argparse.ArgumentParser(description="Draft Add data rows from remuneration-report PDFs.")
    ap.add_argument("paths", nargs="+", type=Path, help="PDFs or folders of PDFs")
    ap.add_argument("--model", help="provider:model, default: the assistant's default")
    ap.add_argument("--index", help="index of every new firm-year, e.g. DAX")
    ap.add_argument("--redo", action="store_true", help="ask the LLM again even if it read the report before")
    ap.add_argument("--images", action="store_true", help="send the pages as images (tables without layout)")
    ap.add_argument("--save", action="store_true", help="save every draft without errors in one build")
    ap.add_argument("--jobs", type=int, default=6, help="reports prepared at once (LLM calls: 3)")
    args = ap.parse_args()
    pdfs = [q for p in args.paths for q in (sorted(p.glob("*.pdf")) if p.is_dir() else [p])]
    model = args.model or next(m["id"] for m in assistant.models() if m["default"])

    def one(pdf: Path) -> tuple[Path, dict | str]:
        data = pdf.read_bytes()
        try:
            if args.redo:
                cache(data, model).unlink(missing_ok=True)
            d = draft(pdf.name, data, model, args.index, args.images)
        except Exception as e:  # one unreadable report does not stop the batch
            return pdf, f"{type(e).__name__}: {e}"
        pdf.with_suffix(".draft.json").write_text(json.dumps(d, ensure_ascii=False, indent=1, default=str))
        return pdf, d

    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(one, pdfs))
    ok, prior = [], []
    for pdf, d in results:
        if isinstance(d, str):
            print(f"✗ {pdf.name}: {d}")
            continue
        errors = [f for c in d["checks"] for f in c["findings"] if f["level"] == "error"]
        n = sum(len(c["rows"]) for c in d["changes"] if c["table"] == "execs")
        print(f"{'✗' if errors else '✓'} {pdf.name}: {n} executives, pages {d['pages']}")
        for note in d["notes"][1:]:
            if not note["message"].startswith("The model:"):
                print(f"    {note['level']}: {note['message']}")
        for f in errors:
            print(f"    error: {f['message']}")
        if not errors and n:
            ok.append(d)
        prior += d["prior"]
    if prior:
        table, _ = compare(prior)
        print("\nPrior year read from the reports vs. the panel:")
        print(table.to_string(index=False))
    if args.save and ok:
        merged: dict[str, list[dict]] = {}
        for d in ok:
            for c in d["changes"]:
                merged.setdefault(c["table"], []).extend(c["rows"])
        added = entry.add([(entry.table(t), rows) for t, rows in merged.items()], "reports pipeline")
        print(f"\nSaved {added} rows from {len(ok)} reports in one panel build.")


if __name__ == "__main__":
    main()
