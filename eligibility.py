"""Match model proposals to verified eligibility clauses and original notices."""

import re
from datetime import date
from html import escape
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, OnErrorOmit, field_validator

from evidence import (FUNDING_RULE, academic_year, eligible_list, find_window,
                      full_time_syria, intake_period, nationality_clause)
from freshness import cycle
from search import Source


class Condition(BaseModel):
    kind: Literal["age", "language", "level", "grade"]
    source_id: int
    quote: str


class Scholarship(BaseModel):
    name: str
    source_id: int
    official: bool = False
    eligibility: Literal["yes", "conditional", "no", "unknown"] = "unknown"
    reason: str = ""
    quote: str = ""
    dates_id: int | None = None
    dates_official: bool = False
    dates_quote: str = ""
    opens: str | None = ""
    closes: str | None = ""
    conditions: list[OnErrorOmit[Condition]] = Field(default_factory=list)

    @field_validator("reason", "quote", "dates_quote", mode="before")
    @classmethod
    def blank_if_absent(cls, value):
        return value or ""

    @field_validator("conditions", mode="before")
    @classmethod
    def valid_conditions(cls, value):
        return value if isinstance(value, list) else []


class Report(BaseModel):
    # A malformed proposal must not discard other verified results.
    scholarships: list[OnErrorOmit[Scholarship]]


# Conservative checks for common contradictions, in addition to the model's review.
SYRIA = re.compile(r"\b(?:syri(?:a|e|sch)|siria|сири[ияй]|suriye|(?:و|ل)?(?:ال|ل|ب)?سوري)\w*", re.I)
ALL_COUNTRIES = re.compile(
    r"\b(?:all|any|every) (?:other )?(?:nationalit|countr|citizenship)"
    r"|(?:irrespective|regardless|independent) of (?:their )?(?:nationality|citizenship)"
    r"|unabhängig von (?:der |ihrer )?Staatsangehörigkeit|بغض النظر عن الجنسية"
    r"|(?:جميع|كافة|كل) (?:الجنسيات|الدول|البلدان|دول العالم)|أي (?:جنسية|دولة)"
    r"|tüm ülkeler|aller länder|allen ländern|toutes (?:les )?nationalités|tous les pays",
    re.IGNORECASE,
)
EXCLUSION = re.compile(
    r"\b(?:except\b(?! for dual citizenship)|exclud|ineligible|not eligible|not (?:open|permitted|allowed)|cannot apply)"
    r"|غير مؤهل|لا يحق|باستثناء|يستثن|مستثن|لا يمكن|عدا|مستبعد",
    re.IGNORECASE,
)
LINK = re.compile(r"://|www\.|@|\b[\w-]{2,}\.[a-z]{2,}\b", re.IGNORECASE)
FOREIGN = re.compile(
    r"(?:open to|eligible for|may be submitted by) (?:all )?foreign (?:citizens|nationals)"
    r"|for foreign students are held to admit foreign citizens"
    r"|foreign (?:citizens|nationals)[^.]{0,145}(?:eligible to (?:apply|participate)|may apply|can participate|can take part)"
    r"|олимпиадн\w+ состязания для иностранных граждан"
    r"|иностранные участники вне зависимости от [^.]{0,80}национальности"
    r"|يمكن (?:لجميع )?المواطنين الأجانب|للمواطنين الأجانب", re.I,
)
NON_EU = re.compile(
    r"\bnon[- ](?:eu|eea)(?:/non[- ](?:schengen|eea))? (?:passport|countries|citizens?|citizenship|students?|nationals?|or non-schengen citizenship)\b"
    r"|cittadinanza extra[ -]ue (?:ed extra-schengen|o di un paese)", re.I,
)
RESTRICTED = re.compile(
    r"foreign (?:citizens|nationals) (?:of|from|living|residing|who reside|only from)\b"
    r"|(?:residing|resident|living) (?:only )?in\b|(?:السوريين|الأجانب) المقيمين (?:في|ب)|من الدول التالية", re.I,
)
PARTICIPATION = re.compile(
    r"eligib|may apply|can apply|open to|applicants? (?:from|must)|nationalit|citizens? of"
    r"|يحق|مؤهل|يمكن|متاح|مفتوح|تقبل|الجنسيات|المشاركة", re.I,
)
SYRIA_RESTRICTION = re.compile(
    r"\b(?:Syrian (?:citizens|nationals|applicants)|(?:citizens|applicants) (?:of|from) Syria)"
    r" (?:are not eligible|cannot apply|are excluded|are ineligible)"
    r"|\b(?:except|excluding) (?:Syrian (?:citizens|nationals)|Syria\b)"
    r"|لا يحق (?:للسوريين|للمواطنين السوريين) التقديم|باستثناء (?:سوريا|السوريين)", re.I,
)


def excerpt(quote: str, source: Source) -> str:
    quote = " ".join(quote.split())
    if 8 <= len(quote) <= 300 and quote in source.text and not LINK.search(quote):
        return quote
    return ""


def link(source: Source, label: str) -> str:
    host = urlsplit(source.url).hostname
    page = f" · ص {source.page}" if source.page else ""
    url = source.url.removesuffix("?embed=1") if host == "t.me" else source.url
    marker = " · قراءة آلية للصورة" if source.ocr else ""
    return f'<a href="{escape(url)}">{label}{page}{marker} · {escape(host)}</a>'


def country_list_status(text: str) -> str:
    """Never infer exclusion from a partial list. Match the count and both boundaries."""
    match = re.search(r"citizen of one of the (\d+) countries listed in the call \(([^()]+)\)", text, re.I)
    if not match:
        return "unknown"
    countries = {c.strip().lower() for c in re.split(r",\s*(?:and )?| and ", match[2]) if c.strip()}
    if len(countries) != int(match[1]) or "..." in match[2] or "…" in match[2]:
        return "unknown"
    return "yes" if SYRIA.search(match[2]) else "no"


def verify_eligibility(item: Scholarship, source: Source, quote: str, sources: dict[int, Source]) -> str:
    if not item.official or not quote or source.ocr:
        return "unknown"
    if re.search(r"citizen of one of the \d+ countries", quote, re.I):
        return country_list_status(source.text)
    if item.eligibility == "no":
        return "no" if SYRIA.search(quote) and EXCLUSION.search(quote) else "unknown"
    if any(SYRIA_RESTRICTION.search(p.text) for p in sources.values() if not p.ocr):
        return "unknown"
    if re.search(r"not have Italian citizenship|not already reside in Italy", quote, re.I):
        if "not have italian citizenship" in source.text.lower() and "not already reside in italy" in source.text.lower():
            return "conditional"
    non_eu = NON_EU.search(quote) and re.search(
        r"may apply|can.*apply|admitted|eligible|scholarships? for|ammessi|riservate|hold a |all non[- ]eu/non[- ]eea countries",
        quote, re.I)
    worldwide = "from all over the world" in quote.lower() and "open to" in quote.lower()
    if not (SYRIA.search(quote) or ALL_COUNTRIES.search(quote) or FOREIGN.search(quote) or non_eu or worldwide):
        return "unknown"
    # Check for a nearby exclusion just outside the selected quote.
    before, _, after = source.text.partition(quote)
    prefix = re.split(r"[.!?؟]", before[-80:])[-1]
    suffix = "" if quote.endswith((".", "!", "?", "؟")) else re.split(r"[.!?؟]", after[:80])[0]
    context = prefix + quote + suffix
    if SYRIA.search(quote) and not PARTICIPATION.search(context) and not eligible_list(source, sources):
        return "unknown"
    if EXCLUSION.search(context) or (item.eligibility == "yes" and RESTRICTED.search(context)):
        return "unknown"
    return "conditional" if non_eu or worldwide else item.eligibility


def grounded_items(report: Report, sources: dict[int, Source], today: date):
    """Prefer exact clauses when GLM skips a programme or cites the wrong page."""
    groups = {}
    for number, source in sources.items():
        if source.program and source.trusted:
            groups.setdefault(source.program, {})[number] = source

    for name, group in groups.items():
        proposed = next((s for s in report.scholarships if s.source_id in group), None)
        proof = next(((n, q) for n, s in group.items() if (q := nationality_clause(s))), None)
        funding = next((i for i, p in group.items() if not p.ocr and FUNDING_RULE.search(p.text)), None)
        if not proof and not proposed and not funding:
            continue
        item = proposed.model_copy() if proposed else Scholarship(name=name, source_id=proof[0] if proof else funding)
        if funding and not proof:
            item.source_id, item.official = funding, True
            item.quote, item.reason, item.eligibility = "", "", "unknown"
        item.name = name + academic_year(group)
        if funding and (intake := intake_period(group)):
            season = re.search(r"\b(Fall|Spring) (20\d\d)", intake[1], re.I)
            if season:
                semester = "خريف" if season[1].lower() == "fall" else "ربيع"
                item.name = f"{name} · {semester} {season[2]}"
        if proof:
            item.source_id, item.quote = proof
            item.official = True
            text = group[item.source_id].text
            if "countries listed in the call" in item.quote.lower():
                item.eligibility = country_list_status(text)
                item.reason = ("سوريا غير مدرجة في قائمة الجنسيات الحصرية. الجنسية السورية وحدها لا تكفي."
                               if item.eligibility == "no" else "وردت سوريا ضمن قائمة الجنسيات المؤهلة.")
            elif "not have italian citizenship" in item.quote.lower():
                item.eligibility = "conditional"
                item.reason = "يشترط عدم الإقامة في إيطاليا وفق تعريف الإعلان."
                if "non-Italian" in text and "English-taught" in text:
                    item.reason += " يُطلب مؤهل أجنبي مقبول والتقديم لبرنامج بالإنجليزية."
            elif NON_EU.search(item.quote):
                item.eligibility = "conditional"
            elif full_time_syria(text):
                item.eligibility = "yes"
                item.reason = "سوريا مدرجة ضمن الدول المؤهلة للدراسة بدوام كامل."
            elif ALL_COUNTRIES.search(item.quote):
                item.eligibility = "yes"
                item.reason = "الجنسية ليست قيدًا على التقديم، وتبقى شروط الجامعة سارية."
            elif SYRIA.search(item.quote) or FOREIGN.search(item.quote):
                item.eligibility = "yes"
                item.reason = ("ذُكرت سوريا أو الجنسية السورية صراحةً في المصدر."
                               if SYRIA.search(item.quote) else
                               "المشاركة متاحة للمواطنين الأجانب عمومًا، ومنهم السوريون، مع مراعاة شروط المرحلة.")
        window = find_window(group, today)
        if window:
            item.dates_id, item.dates_quote, item.opens, item.closes = window
            item.dates_official = True
        yield item

    yield from discovered_items(report, sources, today)


def discovered_items(report, sources, today):
    """Match model citations only inside the same notice and its linked documents."""
    # Partner universities may still show a superseded central deadline.
    programmes = {p.program.casefold() for p in sources.values()
                  if p.program and " · " not in p.program and nationality_clause(p)}
    candidates = []
    recovered = set()
    # Recover a named competition when the source itself gives the title, rule and date.
    for i, page in sources.items():
        if page.program or page.ocr or "International Olympiads" not in page.text:
            continue
        quote = nationality_clause(page)
        name = (re.search(r"take part in the (.{5,85}Olympiads of [^.]{4,80})$", quote)
                or re.search(r"([\w-]+ Open International Olympiads) for foreign students", quote))
        if name and find_window({i: page}, today):
            recovered.add(page.group or page.url)
            candidates.append(Scholarship(name=name[1] + academic_year({i: page}), source_id=i,
                                          eligibility="yes", official=True, quote=quote))
    for proposed in report.scholarships:
        page = sources.get(proposed.source_id)
        if page and (page.group or page.url) not in recovered:
            candidates.append(proposed)
    for item in candidates:
        source = sources.get(item.source_id)
        if not source or source.program or not source.trusted:
            continue
        heading = (source.title + " " + item.name + " " + source.url).lower().replace("-", " ")
        if any(re.search(r"\b" + re.escape(programme) + r"\b", heading) for programme in programmes):
            continue
        item = item.model_copy()
        group = {i: p for i, p in sources.items() if related(source, p) and not p.ocr}
        claimed = cycle(item.name)
        if claimed and claimed != cycle(academic_year(group)):
            continue
        heading = source.title.partition(":")[0].strip()
        if re.search(r"\bscholarships? 20\d\d[/–-]\d{2,4}$", heading, re.I) and heading in source.text:
            item.name = heading
        # Recover the original full passage, including when a model joins two quotes with "...".
        for i, page in group.items():
            if excerpt(item.quote, page) and (SYRIA.search(item.quote) or ALL_COUNTRIES.search(item.quote)
                                               or FOREIGN.search(item.quote) or NON_EU.search(item.quote)
                                               or "from all over the world" in item.quote.casefold()):
                item.source_id = i
                break
        else:
            item.quote = ""
            for i, page in group.items():
                if proof := nationality_clause(page):
                    item.source_id, item.quote = i, proof
                    item.eligibility, item.official = "yes", True
                    item.reason = ""
                    break
        window = find_window(group, today)
        if window:
            item.dates_id, item.dates_quote, item.opens, item.closes = window
            item.dates_official = True
        yield item


def related(source, other):
    if not other or not other.trusted:
        return False
    if source.program or other.program:
        return bool(source.program and source.program == other.program)
    if source.group or other.group:
        return source.group == other.group
    return urlsplit(source.url).hostname == urlsplit(other.url).hostname
