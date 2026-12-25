"""Locate short, exact evidence in the original documents, independent of GLM's wording."""

import re
from datetime import date
from urllib.parse import urldefrag

from deadlines import check_deadline, extract_period, find_application_period
from freshness import cycle

# Each expression locates a published clause, never a decision based on a programme name.
CLAUSE = re.compile(
    r"المشاركة مفتوحة للمواطنين السوريين"
    r"|(?:the )?(?:competition|olympiad) is open to foreign (?:citizens|nationals)[^.:]{0,110}"
    r"|foreign citizens and stateless persons[^.]{0,145}eligible to participate in the Open Doors"
    r"|not have Italian citizenship[^.;]{0,80}; \d+\. not already reside in Italy"
    r"|(?:to be a )?citizen of one of the \d+ countries listed in the call"
    r"|SIRIA / SYRIA\b",
    re.I,
)

NATIONALITY = re.compile(
    r"В конкурсном состязании могут принимать участие иностранные участники вне зависимости от возраста, пола, национальности"
    r"|(?:\d+ )?scholarships to students with a non-EU or non-Schengen citizenship, admitted through the extra-EU admission procedure"
    r"|Foreign citizens who wish to enroll[^.]{0,135}can take part in the [^.]{1,80}"
    r"|(?:The )?[\w-]+ Open International Olympiads for foreign students are held to admit foreign citizens"
    r"|(?:the )?scholarship is awarded (?:irrespective|regardless) of nationality[^.;]{0,50}"
    r"|(?:irrespective|regardless|independent) of (?:their )?(?:nationality|citizenship)"
    r"|(?:hold|have) a non[- ]EU/non[- ]EEA passport"
    r"|(?:eligible countries or regions )?all non[- ]EU/non[- ]EEA countries"
    r"|(?:is )?open to [^.]{0,65}students [^.]{0,35}from all over the world"
    r"|(?:unabhängig von (?:der |ihrer )?Staatsangehörigkeit|بغض النظر عن الجنسية)"
    r"|(?:citizens of all countries|applicants of all nationalities) (?:may|can) apply"
    r"|Scholarships for [^.]{1,85}non-EU/non-Schengen nationals", re.I,
)

# A grant for admitted students is evidence of funding, not of Syrian nationality.
FUNDING_RULE = re.compile(
    r"All admitted students automatically receive the [^.]{1,190}"
    r"|scholarships for [^.]{0,55}national and international students"
    r"|provides competitive, merit-based scholarship programs[^.]{0,130}"
    r"|all (?:accepted|admitted) students [^.]{1,80}(?:scholarship|fellowship)", re.I,
)

# Some universities consider students for funding through their admission application.
INTAKE = re.compile(
    r"(?P<phd>(?:Postgraduate )?Admissions for (?:Fall|Spring) 20\d\d are now open for PhD programs only\. "
    r"Applications will be accepted until \d{1,2} [a-z]+ 20\d\d)"
    r"|(?P<round>(?:Fall|Spring) 20\d\d admission is open to [^.]{1,75}\. "
    r"(?:Activity Date )?Round (?P<n>\d+) application open (?P<start>\d{1,2} [a-z]+ 20\d\d) "
    r"Round (?P=n) application deadline (?P<end>\d{1,2} [a-z]+ 20\d\d))", re.I,
)


def intake_period(group):
    for page in group.values():
        if page.ocr or not (match := INTAKE.search(page.text)):
            continue
        if match["phd"]:
            _, _, end = extract_period(match[0])
            if end:
                return page, match[0], "", end, "الدكتوراه فقط"
        else:
            _, _, end = extract_period("Application deadline " + match["end"])
            _, start, _ = extract_period("Applications open " + match["start"])
            if start and end and start <= end:
                return page, match[0], start, end, "الجولة " + match["n"]
    return None


def nationality_clause(page):
    if page.ocr:
        return ""
    if match := CLAUSE.search(page.text) or NATIONALITY.search(page.text):
        return match[0]
    # A country selector or a partial study list does not prove full-degree eligibility.
    if full_time_syria(page.text):
        return "Syrian Arab Republic"
    return ""


def full_time_syria(text):
    heading = "For full time programmes, students can apply from the following Sending Partners"
    _, found, countries = text.partition(heading)
    return bool(found and "Syrian Arab Republic" in countries.partition(".")[0])

# Avoid unrelated dates on a page (e.g. interviews or the publication of results).
WINDOW = re.compile(
    r"\d{1,2} [a-z]+ 20\d\d [-–] \d{1,2} [a-z]+ 20\d\d Registration \(active\)"
    r"|Registration for the [^.]{1,95}?tracks is open from [^.]{1,70}?20\d\d"
    r"|registration and portfolio submission: [^.]{1,60}?20\d\d"
    r"|[a-z]+ \d+, 20\d\d [—–-] [a-z]+ \d+, 20\d\d Application deadlines for participation in the Olympiads"
    r"|\d(?:st|nd|rd) application period: [^)]{8,60}"
    r"|DEADLINE [A-Za-z]+ \d{1,2}(?:st|nd|rd|th)? 20\d\d"
    r"|Online applications must be submitted [^.]{0,100}?and \d{1,2}\w* [a-z]+ 20\d\d"
    r"|deadline for submitting your application is [a-z]+,? \d+\w* 20\d\d"
    r"|The deadline for submitting the complete application: \d+ [a-z]+ 20\d\d(?:,? \d+ p\.m\. \([^)]{1,35}\))?"
    r"|Apply by [a-z]+ \d+, 20\d\d\. This deadline applies to programme admission and scholarships"
    r"|(?:the )?deadline for applications is (?:[a-z]+ \d{1,2},?|\d{1,2} [a-z]+) 20\d\d"
    r"|Registration for the [^.]{1,80}?will be open from [^.]{1,35}?20\d\d to [^.]{1,25}?20\d\d"
    r"|Applications to take part in [^.]{1,88}between \d+ [a-z]+ 20\d\d and \d+[.:]\d+(?:pm)?"
    r"(?: noon)? \(Italian time\) on \d+ [a-z]+ 20\d\d"
    r"|Candidates must submit their application [^.]{0,110}?from \d+ [a-z]+ 20\d\d to \d+ [a-z]+ 20\d\d(?: \([^)]{1,45}\))?"
    r"|النتائج النهائية [^!]{0,180}للعام الدراسي 20\d\d/20\d\d",
    re.I,
)


def eligible_list(source, sources) -> bool:
    """Check that the list heading and the country name occur in the same document."""
    pdf = urldefrag(source.url).url
    return full_time_syria(source.text) or any(
        urldefrag(s.url).url == pdf and not s.ocr and "list of eligible foreign countries" in s.text.lower()
        for s in sources.values())


def academic_year(group) -> str:
    """Use the call heading, not references to renewals and later instalments."""
    for source in group.values():
        if source.page > 1:
            continue
        if year := cycle(source.text[:3500]):
            return f" · {year}/{str(year+1)[-2:]}"
    return ""


def find_window(group, today: date):
    """Select a verifiable current or next round before an expired one."""
    windows = []
    order = {"open": 0, "today": 0, "upcoming": 1, "unknown": 2, "closed": 3}
    for number, source in group.items():
        if source.ocr:
            continue
        for match in WINDOW.finditer(source.text):
            quote = match[0]
            if quote.startswith("النتائج النهائية"):
                windows.append((3, number, quote, "", ""))
                continue
            quote, start, end = extract_period(quote)
            state, _ = check_deadline(quote, start, end, today)
            if quote and (start or end):
                windows.append((order[state], number, quote, start, end))
    if windows:
        return min(windows, key=lambda row: row[0])[1:]
    periods = {}
    for number, source in group.items():
        if not source.ocr:
            quote, start, end = find_application_period(source.text)
            if quote:
                periods.setdefault((start, end), (number, quote, start, end))
    if len(periods) == 1:
        return next(iter(periods.values()))
    return None


def exact_passages(text: str) -> list[str]:
    """Return verbatim candidates so the model does not need to reproduce long tables."""
    return [text[max(0, m.start() - 115):m.end() + 300]
            for pattern in (CLAUSE, NATIONALITY, FUNDING_RULE, WINDOW) for m in pattern.finditer(text)]
