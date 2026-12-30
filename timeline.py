"""Distinguish scholarship, admission, file completion and nomination dates."""

import re
from dataclasses import dataclass, replace
from datetime import date
from html import escape
from urllib.parse import urldefrag

from deadlines import (APPLICATION, UNKNOWN, check_deadline, extract_period, find_extension, find_openings,
                       normalize, other_deadlines)
from eligibility import Scholarship, excerpt, link, related
from evidence import FUNDING_RULE, intake_period
from freshness import intake_year
from search import Source


@dataclass
class Schedule:
    state: str
    lines: list[str]
    opens: str = ""
    closes: str = ""
    source: Source | None = None


def deadline_lines(item: Scholarship, source: Source, sources: dict[int, Source], today: date):
    dates_source = sources.get(item.dates_id)
    missing = Schedule("unknown", ["\n" + UNKNOWN[1]])
    if not related(source, dates_source) or dates_source.ocr:
        return missing
    if not (item.official if dates_source == source else item.dates_official):
        return missing

    dates = excerpt(item.dates_quote, dates_source)
    if not dates:
        return missing
    _, start, end = extract_period(dates)
    state, label = check_deadline(dates, start or item.opens or "", end or item.closes or "", today)
    notices = [s for s in sources.values() if related(source, s)]
    extra = ""
    if dates.startswith("النتائج النهائية") and "مرحلة الأولى" in dates and re.search(r"20\d\d/20\d\d", dates):
        state = "closed"
        label = "صدرت نتائج المرحلة الأولى. التقديم لهذه الدورة مغلق. لم يتأكد فتح الدورة التالية."
        notice = next((s for s in notices if "سيبدأ استقبال الطلبات" in s.text), None)
        if notice:
            extra = link(notice, "تنويه عن بدء استقبال الطلبات قريبًا")
    elif (state, label) == UNKNOWN or not APPLICATION.search(normalize(dates)):
        return missing
    elif state == "open" and re.search(r"time window|provisional|depending on the session", dates, re.I):
        state, label = "unknown", "هذه فترة عامة. راجع جولة القبول الخاصة بك قبل التقديم."
        start = end = ""
    elif "programme admission and scholarships" in dates.lower():
        prefix = dates_source.text.partition(dates)[0][-120:].lower()
        if "non-european applicants" not in prefix:
            return missing
        label += " الموعد للقبول والمنحة معًا ضمن فئة المتقدمين من خارج أوروبا."
    elif "early session" in dates.lower():
        label += " هذا الموعد يخص جولة القبول المبكرة فقط."
    elif state == "unknown" and end and re.search(
        r"application period [^.]{0,180}is now open|admission for [^.]{0,80}scholarship opens to international applicants",
        dates_source.text, re.I,
    ):
        state, label = "open", f"تعلن الجامعة فتح التقديم. آخر موعد {end}."
    elif "2nd application period" in dates:
        context = dates_source.text.partition(dates)[0][-160:]
        if "no scholarships were awarded" in context:
            scope = "غير محدودة" if "unlimited access" in context else "محدودة"
            label = label.replace("التقديم", "طلب القبول")
            label += f" الجولة الثانية للبرامج {scope} المقاعد. المنحة استثنائية في البرامج التي لم تمنحها بالجولة الأولى."
            notice = next((s for s in notices if "Padua Excellence scholarships" in s.text
                           and "may be assigned within the Second Call" in s.text), None)
            if notice:
                extra = link(notice, "برامج قد تتاح فيها المنحة")

    if source.program == "RUDN":
        label = "بحسب جدول الجامعة العام، " + label
    lines = [f"\n<b>{escape(label)}</b>", f"«{escape(dates)}»"]
    if dates_source.url != source.url:
        lines.append(link(dates_source, "مصدر الموعد"))
    if extra:
        lines.append(extra)
    return Schedule(state, lines, start, end, dates_source)


def timeline(item, source, group, today):
    """Never move an admission or nomination cutoff to the funding deadline."""
    intake = intake_period(group)
    if intake and any(not p.ocr and FUNDING_RULE.search(p.text) for p in group.values()):
        page, quote, start, end, track = intake
        state = "open"
        if end <= today.isoformat():
            state = "today" if end == today.isoformat() else "closed"
        elif start and start > today.isoformat():
            state = "upcoming"
        period = f"من {start} حتى {end}" if start else f"حتى {end}"
        return Schedule(state, [f"\n<b>فترة طلب القبول ({track}) {period}.</b>", f"«{escape(quote)}»",
                                link(page, "موعد القبول الجامعي")], start, end, page)
    deadlines, extensions = {}, {}
    for i, page in group.items():
        if page.ocr:
            continue
        if extension := find_extension(page.text, today):
            quote, end = extension
            if excerpt(quote, page):
                extensions[end] = (page, quote)
        for kind, quote, end in other_deadlines(page.text):
            if excerpt(quote, page) and abs(int(end[:4]) - today.year) <= 1:
                deadlines.setdefault(kind, {}).setdefault(end, (i, quote))

    funding = deadlines.pop("funding", {})
    other = {d for dates in deadlines.values() for d in dates}
    if (item.closes in other and item.closes not in funding
            and "programme admission and scholarships" not in item.dates_quote.lower()):
        item.dates_id = None
    if not item.dates_id and len(funding) == 1:
        item.closes, (item.dates_id, item.dates_quote) = next(iter(funding.items()))
        item.opens, item.dates_official = "", True
    schedule = deadline_lines(item, source, group, today)
    state, lines, primary = schedule.state, schedule.lines, schedule.closes
    if extensions:
        end = max(extensions)
        page, quote = extensions[end]
        if not primary or end >= primary:
            primary = end
            state = "closed" if end < today.isoformat() else "today" if end == today.isoformat() else "unknown"
            if state == "unknown" and item.opens and item.opens <= today.isoformat() and item.dates_id:
                _, start, _ = extract_period(item.dates_quote)
                if start and start == item.opens:
                    state = "open"
            label = "انتهى التقديم بعد التمديد في" if state == "closed" else "مُدّد آخر موعد للتقديم إلى"
            hour = re.search(r"(\d{1,2}) p\.m\. \( *(?:CET|Central European Time) *\)", quote, re.I)
            time = f" الساعة {int(hour[1]) % 12 + 12}:00 بتوقيت وسط أوروبا" if hour else ""
            lines = [f"\n<b>{label} {end}{time}.</b>", f"«{escape(quote)}»", link(page, "إعلان التمديد")]
    for kind, label in (("admission", "آخر موعد لطلب القبول"), ("local", "آخر موعد للتقديم لدى جهة الترشيح"),
                        ("completion", "آخر موعد لاستكمال الملف")):
        dates = deadlines.get(kind, {})
        if "misis.ru/applicants/scholarships/quota" in source.url and kind == "admission":
            lines.append("لم أتحقق من موعد الحصة لدى الجهة السورية. تاريخ الجامعة العام لا يحسم الموعد المحلي.")
        elif len(dates) == 1:
            end, (i, quote) = next(iter(dates.items()))
            if kind == "admission" and "luiss" in group[i].url:
                label = "آخر موعد لطلب اختبار القبول"
            lines.append(f"{link(group[i], label)} — {end}")
        elif len(dates) > 1:
            lines.append(f"{label} يختلف حسب المسار. راجع الإعلان الرسمي.")
    nomination = next((p for p in group.values() if not p.ocr and re.search(
        r"Sending Partner nominate the applicant|nomination (?:is )?required|يشترط الترشيح", p.text, re.I)), None)
    if nomination:
        lines.append(link(nomination, "يشترط ترشيح الجهة المرسلة"))
        if not deadlines.get("local"):
            lines.append("لم أتحقق من موعد التقديم لدى الجهة السورية. الموعد الدولي لا يحدده.")
    return Schedule(state, lines, schedule.opens, primary, schedule.source)


def add_opening(schedule: Schedule, pages: list[Source], today: date, year: int | None) -> Schedule:
    if schedule.opens or schedule.state == "closed":
        return schedule
    openings = {}
    expected_end = schedule.closes
    cutoff_doc = urldefrag(schedule.source.url).url if schedule.source else ""
    anchor_year = year or (int(expected_end[:4]) if expected_end else None)
    # The same call can publish its starting date in a separate notice.
    for page in pages:
        if page.ocr:
            continue
        edition = intake_year(page.text) or intake_year(page.url)
        if year and edition and edition != year:
            continue
        same_doc = urldefrag(page.url).url == cutoff_doc
        for quote, start, end in find_openings(page.text):
            if expected_end and (start > expected_end or end and end != expected_end):
                continue
            if not (same_doc or end and end == expected_end or edition and edition == year):
                continue  # A standalone date must identify this call.
            if anchor_year and int(start[:4]) not in {anchor_year - 1, anchor_year}:
                continue
            if (re.search(r"(?<!non-)(?<!non )\beuropean (?:students|applicants)\b", quote, re.I)
                    and not re.search(r"non[- ]european", quote, re.I)):
                continue
            if excerpt(quote, page):
                openings.setdefault((start, end), (page, quote))
    if len(openings) != 1:
        return schedule
    (start, end), (page, quote) = next(iter(openings.items()))
    if not expected_end and end:
        state, label = check_deadline(quote, start, end, today)
        if (state, label) != UNKNOWN:
            lines = [f"\n<b>{escape(label)}</b>", f"«{escape(quote)}»", link(page, "مصدر فترة التقديم")]
            return Schedule(state, lines, start, end, page)
    state = schedule.state
    if start > today.isoformat():
        state = "upcoming"
    elif schedule.closes and state == "unknown":
        state = "open"
    lines = [line.replace(" لم أتحقق من تاريخ فتح التقديم.", "") for line in schedule.lines]
    if lines and lines[0] == "\n" + UNKNOWN[1]:
        lines[0] = "\nلم أتحقق من آخر موعد للتقديم لهذه الدورة."
    lines.extend([f"<b>تاريخ فتح التقديم {start}.</b>", f"«{escape(quote)}»", link(page, "مصدر تاريخ الفتح")])
    return replace(schedule, state=state, lines=lines, opens=start)
