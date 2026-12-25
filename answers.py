"""Render verified, ranked scholarships as linked Telegram messages."""

import asyncio
import re
from dataclasses import dataclass
from datetime import date
from html import escape
from urllib.parse import urlsplit

from applications import application_links
from criteria import ENROLLED, criteria_lines, funding_scope, student_scope
from eligibility import (ALL_COUNTRIES, FOREIGN, LINK, NON_EU, SYRIA, Report, Scholarship,
                         excerpt, grounded_items, link, related, verify_eligibility)
from evidence import FUNDING_RULE, intake_period
from freshness import current_sources, cycle
from search import Source
from timeline import timeline


LABELS = {
    "yes": "نعم، من حيث الجنسية",
    "conditional": "التقديم مشروط",
    "no": "لا، وفق شروط هذه الدورة",
    "unknown": "غير مؤكدة",
}


@dataclass
class Card:
    text: str
    pages: list[Source]
    state: str
    status: str


def cards(report: Report, sources: dict[int, Source], today: date | None = None, *,
          question="", failed_pdfs=()) -> list[Card]:
    """Only the search layer supplies clickable URLs."""
    today = today or date.today()
    sources = current_sources(sources, today, question)
    messages = []
    for item in grounded_items(report, sources, today):
        source = sources.get(item.source_id)
        name = " ".join(item.name.split())[:150]
        if not source or not source.trusted or not name or LINK.search(name):
            continue
        group = {i: p for i, p in sources.items() if related(source, p)}
        pages = list(group.values())
        scope, proof, restriction = student_scope(pages)
        restricted = scope in {"exchange", "enrolled"}
        if restricted and not re.search(r"تبادل|مسجل|إ?يراسموس|exchange|enrolled|erasmus|توشيا|tuscia", question, re.I):
            continue
        quote = excerpt(item.quote, source)
        status = verify_eligibility(item, source, quote, group)
        if restricted and "indipendentemente dal paese di cittadinanza" in restriction.lower():
            status = "conditional"
            item.reason = "الجنسية لا تمنع التقديم، ويُشترط التسجيل في الجامعة المذكورة."
            quote, source = restriction, proof
        incomplete = source.group in failed_pdfs or any(p.incomplete for p in pages)
        if incomplete:
            status = "unknown"
        reason = " ".join(item.reason.split())
        if LINK.search(reason):
            reason = ""
        if status == "conditional" and NON_EU.search(quote):
            reason = "تشمل الفئات المذكورة طلابًا من خارج الاتحاد الأوروبي. تحقّق من شروط القبول والإقامة الخاصة بك."
            if "Ammissione Extra-UE" in source.text or "extra-EU admission procedure" in source.text:
                reason = "يشترط القبول في السنة الأولى عبر مسار المتقدمين من خارج الاتحاد الأوروبي وشنغن."
                if "awaiting the results of their admission applications may also apply" in source.text:
                    reason += " يمكن تقديم طلب المنحة أثناء انتظار نتيجة القبول."
            elif re.search(r"non[- ]EU/non[- ]EEA", quote, re.I):
                reason = "الجواز السوري يحقّق شرط الجنسية من خارج الاتحاد الأوروبي والمنطقة الاقتصادية الأوروبية."
                if "not eligible for the lower EU/EEA tuition fee" in source.text:
                    reason += " يُشترط أيضًا عدم استحقاق رسوم الاتحاد المخفّضة."
        if status == "conditional" and "from all over the world" in quote.casefold():
            reason = "البرنامج متاح عالميًا. تحقّق من الفئة الإقليمية التي تنطبق عليك وتقدّم لاختيار المنحة."
        if status == "yes" and ALL_COUNTRIES.search(quote):
            reason = "تشمل القاعدة جميع الجنسيات، بما فيها السورية، مع مراعاة بقية شروط البرنامج."
        if status == "yes" and FOREIGN.search(quote) and not SYRIA.search(quote):
            reason = "تشمل القاعدة العامة المواطنين الأجانب، ومنهم السوريون. القبول يخضع لشروط البرنامج."
        if status == "conditional" and not reason:
            status = "unknown"

        lines = [f"<b>{escape(name)}</b>", f"أهلية السوريين — <b>{LABELS[status]}</b>"]
        if restricted:
            label = "تبادل طلابي" if scope == "exchange" else "للطلاب المسجّلين"
            if ENROLLED.search(restriction):
                label += "، يشترط التسجيل المسبق في الجامعة"
            lines.append(link(proof, label))
            if quote != restriction:
                lines.append(f"«{escape(restriction)}»")
        elif scope == "degree":
            lines.append(link(proof, "يشمل دراسة لدرجة كاملة"))
        funding, coverage = funding_scope(pages)
        if funding:
            lines.append(link(funding, coverage))
        rule = next((p for p in pages if not p.ocr and FUNDING_RULE.search(p.text)), None)
        if rule:
            if "no separate application" in rule.text.lower() and "automatically receive" in rule.text.lower():
                lines.append(link(rule, "الزمالة تلقائية للمقبولين، مع استثناءات للرعاية الخارجية والشراكات"))
            elif "indicate their interest in scholarship" in rule.text.lower():
                lines.append(link(rule, "تمويل تنافسي للطلاب الدوليين، اطلب النظر في المنحة أثناء التقديم للقبول"))
        if incomplete:
            lines.append("تعذّرت قراءة ملف PDF أو بعض صفحاته. راجع الشروط الأصلية قبل التقديم.")
        if status == "unknown":
            lines.append("لم أجد دليلًا رسميًا كافيًا يحسم شرط الجنسية السورية.")
        elif reason:
            lines.append(escape(reason[:400]))
        if quote and status != "unknown":
            lines.append(f"«{escape(quote)}»")
        lines.append(link(source, "مصدر الأهلية" if quote and status != "unknown" else "صفحة البرنامج"))

        state, timing = timeline(item, source, group, today)
        lines.extend(timing)
        hints = {c.kind: (page, q) for c in item.conditions
                 if (page := group.get(c.source_id)) and not page.ocr and (q := excerpt(c.quote, page))}
        if rule and (intake := intake_period(group)):
            # A general admissions page can contain different GPA minima per programme.
            page, quote, _, _, track = intake
            stages = re.search(r"open to ([^.]{1,75})\.", quote, re.I)
            level = stages[1] if stages else track
            if "MS, MS/PhD, and PhD" in level:
                level = "ماجستير، مسار ماجستير ودكتوراه، دكتوراه"
            lines.append(link(page, "المرحلة") + " — " + escape(level))
            lines.append("تختلف متطلبات اللغة والمعدل حسب المسار. راجع شروط البرنامج المحدد.")
        else:
            lines.extend(criteria_lines(pages, hints))
        image = next((p for p in pages if p.ocr and (not p.page or p == source)), None)
        if image:
            lines.append(link(image, "راجع الإعلان المصوّر للتأكد من النص"))
        rank = {"open": 0, "today": 0, "upcoming": 1, "unknown": 2, "closed": 3}
        score = (rank[state] if status != "no" else 4, status == "unknown", bool(source.program))
        key = source.program or source.group or source.url
        if not source.program and "Open International Olympiads" in name:
            key = (source.domain or urlsplit(source.url).hostname, "Open International Olympiads", cycle(name))
        messages.append((score, name.casefold(), key, Card("\n".join(lines), pages, state, status)))
    selected, names, groups = [], set(), set()
    for _, name, group, card in sorted(messages, key=lambda row: row[0]):
        if name not in names and group not in groups:
            selected.append(card)
            names.add(name)
            groups.add(group)
    return selected[:3]


def render(report: Report, sources: dict[int, Source], today: date | None = None) -> list[str]:
    return [card.text for card in cards(report, sources, today)]


async def render_checked(report, research, today, *, results=None):
    """Only contact submission portals for results the student will see."""
    async def finish(card):
        if card.state == "closed" or card.status == "no":
            return card.text
        links = await application_links(research.http, card.pages, allowed=research.allowed)
        lines = [card.text]
        if any("olymp.rudn.ru/eng/guide" in page.url for page in card.pages):
            lines.append("راجع تاريخ مرحلة دراستك في بوابة التسجيل، فقد يختلف عن الجدول العام.")
        if not links:
            lines.append("لم أتحقق من رابط تقديم مباشر. راجع الإعلان الرسمي أعلاه.")
        for label, url in links:
            lines.append(f'<a href="{escape(url)}">{escape(label)}</a>')
        return "\n".join(lines)

    if results is None:
        results = cards(report, research.sources, today, question=research.question,
                        failed_pdfs=research.failed_pdfs)
    return list(await asyncio.gather(*(finish(card) for card in results)))
