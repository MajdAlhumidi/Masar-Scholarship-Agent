"""Read application dates from a short, verbatim passage and verify proposed dates."""

import re
from datetime import date


MONTHS = (
    "january|jan|januar|gennaio|января|январь|يناير|كانون الثاني",
    "february|feb|februar|febbraio|февраля|февраль|فبراير|شباط",
    "march|mar|märz|maerz|marzo|марта|март|مارس|آذار|اذار",
    "april|apr|aprile|апреля|апрель|أبريل|ابريل|نيسان",
    "may|mai|maggio|мая|май|مايو|أيار|ايار",
    "june|jun|juni|giugno|июня|июнь|يونيو|حزيران",
    "july|jul|juli|luglio|июля|июль|يوليو|تموز",
    "august|aug|agosto|августа|август|أغسطس|اغسطس|آب",
    "september|sep|sept|settembre|сентября|сентябрь|سبتمبر|أيلول|ايلول",
    "october|oct|oktober|ottobre|октября|октябрь|أكتوبر|اكتوبر|تشرين الأول|تشرين الاول",
    "november|nov|novembre|ноября|ноябрь|نوفمبر|تشرين الثاني",
    "december|dec|dezember|dicembre|декабря|декабрь|ديسمبر|كانون الأول|كانون الاول",
)
MONTH_NUMBER = {name: i for i, names in enumerate(MONTHS, 1) for name in names.split("|")}
HUNGARIAN = "január február március április május június július augusztus szeptember október november december"
MONTH_NUMBER.update({name: i for i, name in enumerate(HUNGARIAN.split(), 1)})
MONTH = "(?:" + "|".join(MONTHS) + ")"
DATE = re.compile(
    rf"\b(?:(?P<iso>20\d\d[-./]\d{{1,2}}[-./]\d{{1,2}})"
    rf"|(?P<numeric>\d{{1,2}}[-./]\d{{1,2}}[-./]20\d\d)"
    rf"|(?P<hy>20\d\d)\.? (?P<hm>{'|'.join(HUNGARIAN.split())}) (?P<hd>\d{{1,2}})"
    rf"|(?:(?P<day>\d{{1,2}})\.? (?P<month>{MONTH})\.?"
    rf"|(?P<month_first>{MONTH})\.? (?P<day_last>\d{{1,2}}))"
    rf"(?: (?P<year>20\d\d))?)\b"
)
RANGE = re.compile(r"[-–—]|to|through|until|al|bis(?: zum)?|по|до|إلى|الى|حتى|لغاية|and (?:will )?close[sd]?(?: on)?")
DEADLINE = re.compile(
    r"deadline|apply by|close[sd]?|until|at the latest|submit(?:ted)? (?:your application )?by"
    r"|scadenza|entro|bewerbungsfrist|bewerbungsschluss|spätestens|\bbis\b|до |по |[آا]خر موعد|حتى|ينتهي|لغاية"
)
APPLICATION = re.compile(
    r"\b(?:applications?|apply|registration|deadline|submissions?|early session and hec|domand\w+|candidatur\w+|scadenza"
    r"|bewerbung\w*|bewerben|регистраци\w*|заяв\w*)\b|تقديم|تسجيل|الطلبات|الترشح"
)
OTHER_EVENT = re.compile(
    r"results?|announc|winners?|interviews?|enrol+ment|matriculation|publication"
    r"|(?:second|2|third|3) stage|stage (?:2|3|ii)\b|exam(?:ination)?s?\b|application review"
    r"|graduatori|immatricolaz|результат|зачислен|второй этап|نتائج|الفائز|الالتحاق|المقابلات"
    r"|not (?:yet )?(?:open|accepting|available)|لن (?:يفتح|يبدأ)|ergebnis|auswahlgespräch|immatrikulation"
)
CLOSED = re.compile(
    r"\b(?:are|is|has|have|applications?|registration) (?:now |already |been )*closed\b"
    r"|no longer accepting|завершена регистрация|регистрация завершена|candidature chiuse"
    r"|أُ?غلق باب|تم إغلاق|انتهى التقديم|التقديم مغلق"
)
COMPLETION = re.compile(
    r"application (?:needs to|must|has to) be complete(?:d)? by\b|deadline (?:for|to) complet(?:ing|e) "
    r"(?:the |your )?application|استكمال (?:الملف|الطلب|المستندات)"
)
UNKNOWN = ("unknown", "لم أتحقق من موعد التقديم لهذه الدورة.")


def normalize(quote: str) -> str:
    text = quote.casefold().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩,،", "0123456789  "))
    # PDF extraction can split ordinal suffixes off the day, e.g. "May 15 th".
    text = re.sub(r"(?<=\d)\s*(?:st|nd|rd|th)\b", "", text)
    return " ".join(text.split())


def read_date(match: re.Match, shared_year: int = 0) -> date:
    if match["hy"]:
        return date(int(match["hy"]), MONTH_NUMBER[match["hm"]], int(match["hd"]))
    if match["iso"] or match["numeric"]:
        a, b, c = map(int, re.split("[-./]", match[0]))
        if match["iso"]:
            return date(a, b, c)
        if a <= 12:
            raise ValueError("Ambiguous day/month order")
        return date(c, b, a)
    month = MONTH_NUMBER[match["month"] or match["month_first"]]
    return date(int(match["year"] or shared_year), month, int(match["day"] or match["day_last"]))


def read_period(text: str) -> tuple[date | None, date | None]:
    """Only share the closing year within a single unambiguous application window."""
    dates = list(DATE.finditer(text))
    if len(dates) not in (1, 2) or OTHER_EVENT.search(text) or COMPLETION.search(text):
        return None, None
    try:
        last = read_date(dates[-1])
        if len(dates) == 2:
            first = read_date(dates[0], last.year)
            join = text[dates[0].end():dates[1].start()].strip()
            join = re.sub(r"^(?:and )?(?:until|and) \d{1,2}[:.]\d{2}(?:pm|am)?(?: noon)?(?: \(italian time\))? on$", "until", join)
            between = join == "and" and text[:dates[0].start()].endswith("between ")
            if first <= last and (RANGE.fullmatch(join) or between):
                return first, last
        elif DEADLINE.search(text):
            return None, last
        elif re.search(r"\b(?:opens?|starts?|from|dal|ab|beginnt|с)\b|начн|يفتح|يبدأ|اعتبار", text):
            return last, None
    except ValueError:
        pass  # Invalid date, missing year, or ambiguous numeric format.
    return None, None


def extract_period(text: str) -> tuple[str, str, str]:
    """Keep the original application passage as evidence, including times and time zones."""
    normalized = normalize(text)
    if len(text) > 300 or not APPLICATION.search(normalized) or CLOSED.search(normalized):
        return "", "", ""
    start, end = read_period(normalized)
    if not start and not end:
        return "", "", ""
    return text.strip(), start.isoformat() if start else "", end.isoformat() if end else ""


def check_deadline(quote: str, opens: str, closes: str, today: date) -> tuple[str, str]:
    text = normalize(quote)
    if OTHER_EVENT.search(text) or not re.search(r"\b20\d\d\b", text):
        return UNKNOWN
    is_application = APPLICATION.search(text)
    if is_application and CLOSED.search(text):
        return "closed", "التقديم مغلق لهذه الدورة."
    start, end = read_period(text)
    if (opens and opens != str(start)) or (closes and closes != str(end)):
        return UNKNOWN
    if not is_application:
        dates = list(DATE.finditer(text))
        if not start or not end or text[:dates[0].start()] or text[dates[-1].end():].strip(" ."):
            return UNKNOWN
    if not opens:
        start = None
    if not closes:
        end = None

    if start and start > today:
        return "upcoming", f"يبدأ التقديم في {start}" + (f" وينتهي في {end}." if end else ".")
    if not end:
        return UNKNOWN
    if end < today:
        return "closed", f"انتهى التقديم في {end}."
    if end == today:
        return "today", f"آخر موعد للتقديم اليوم {end}. تحقّق من ساعة الإغلاق."
    if not start:
        return "unknown", f"آخر موعد للتقديم {end}. لم أتحقق من تاريخ فتح التقديم."
    return "open", f"التقديم مفتوح من {start} حتى {end}."


# Keep the exact sentence for citations. The date parser above handles calendar
# validity. These patterns decide which type of deadline the sentence describes.
EXTENSION = re.compile(
    r"\bextended (?:from .{1,42} )?(?:to|until|through)\b|prorogat[aoie] (?:fino )?al\b"
    r"|продл[её]н\w* .{0,48}?(?:до|по)\b|meghosszabbít\w*|verlängert bis(?: zum)?\b"
    r"|(?:تمديد|مُ?دّ?د(?:ت)?) .{0,85}?(?:حتى|لغاية|إلى|ليصبح)"
)
UNCONFIRMED = re.compile(
    r"\b(?:not|never|may be|might|could|would|if|no extension|non|nicht|не|nem|может)\b"
    r"|لن |لم |لا تمديد|\bقد يتم|إمكانية|رفض|غير مؤكد|[?؟]"
)
LOCAL = re.compile(r"sending partner|local nomination|syrian ministry|ministry of higher education in syria|وزارة التعليم|الترشيح المحلي|الجهة المرسلة")
ADMISSION = re.compile(r"\badmissions?\b|(?:luiss|take the) test|ammissione|zulassung|القبول|поступлени|felvételi")
FUNDING = re.compile(r"scholarship|funding|financial aid|bors[ae] di studio|stipendi(?:um|en)|المنح|стипенди|ösztöndíj")
CUTOFF = re.compile(r"deadline|\bby\b|until|no later than|scadenza|entro|срок|до |határid|آخر|حتى|ينتهي")
SENTENCE = re.compile(
    rf".+?(?:[!?؟;؛\n]|\.(?=\s+(?!(?:{MONTH}|{'|'.join(HUNGARIAN.split())})\b)[^\d\s(])"
    r"|\s+(?=https?://)|(?<=\d{4})\s+(?=the application\b)|$)", re.I
)
YEAR = re.compile(r"[2٢][0٠]\d\d")


def _passages(text: str):
    # Avoid splitting decimal times (12.00), URLs, and Hungarian year prefixes.
    for match in SENTENCE.finditer(text):
        quote = match[0].strip()
        if not YEAR.search(quote):
            continue
        # HTML can join many heading labels to the first sentence of a paragraph.
        if len(quote) > 300:
            quote = quote[-300:].partition(" ")[2]
            statement = re.search(r"\bApplications? (?:to|for|must|deadline|phase|period)\b", quote)
            if statement:
                quote = quote[statement.start():]
        normalized = normalize(quote)
        if not OTHER_EVENT.search(normalized):
            start = match.end() - len(quote)
            yield quote, normalized, text[max(0, start - 240):start].casefold()


SUBMISSION = re.compile(
    r"\b(?:applications? (?:deadline|period|window|phase|close|open|from|must be submitted)"
    r"|deadline (?:for|to) (?:applications?|apply)|apply (?:by|until|from)|registration (?:period|deadline|from)"
    r"|submit(?:ted)? (?:your |the )?application|bewerbungs(?:frist|schluss|zeitraum|phase)|bewerben)\b"
    r"|التقديم|التسجيل|تقديم الطلبات|استقبال الطلبات"
)


def find_application_period(text: str) -> tuple[str, str, str]:
    """Accept a single explicit submission window, never a later file-completion date."""
    found = {}
    for quote, line, _ in _passages(text):
        if not SUBMISSION.search(line) or LOCAL.search(line) or ADMISSION.search(line):
            continue
        if COMPLETION.search(line) or EXTENSION.search(line) or re.search(
            r"\b(?:round|renewal|nomination|tuition|interview|tentative|provisional|might|not|nicht)\b"
            r"|(?:first|second|third|\d+(?:st|nd|rd|th)?) application period|[?؟]|الترشيح|التجديد|الجولة", line
        ):
            continue
        # A PDF often appends the application portal after the closing date.
        quote = re.sub(r"\s+(?:via|through) [\w -]{1,50}:$", "", quote, flags=re.I)
        quote, start, end = extract_period(quote)
        if end:
            found.setdefault((start, end), quote)
    if len(found) == 1:
        (start, end), quote = next(iter(found.items()))
        return quote, start, end
    return "", "", ""


OPENING = re.compile(
    r"\b(?:applications?|registration)(?: period| window)?(?: for [^.!?؛]{2,75}?)? "
    r"(?:opening(?: date)?|(?:will )?(?:open(?:s|ed)?|start(?:s|ed)?|begin(?:s)?)"
    r"|(?:are |is |will be )?(?:open|accepted) (?=from |as of )|(?=from ))"
    r"(?: ?(?:from|on|as of))?[: ]+"
    r"|\b(?:le candidature (?:si )?aprono|apertura (?:delle candidature|delle domande))(?: il| dal)? "
    r"|(?:при[её]м заявок|регистрация) (?:начинается|начн[её]тся|открывается)(?: с)? "
    r"|(?:يبدأ|يفتح|فتح) (?:باب |استقبال )?(?:التقديم|التسجيل|الطلبات)(?: في| من| اعتبارًا من)?[: ]+", re.I,
)


def find_openings(text: str):
    """Yield explicit opening dates, excluding publication, enrolment and local deadlines."""
    if not OPENING.search(text):
        return
    for quote, line, _ in _passages(text):
        part = OPENING.search(line)
        if not part or UNCONFIRMED.search(re.sub(r"\bnon[- ](?:european|eu)\b", "", line)):
            continue
        if (LOCAL.search(line) or COMPLETION.search(line) or EXTENSION.search(line)
                or re.search(r"\b(?:renewal|exchange|tentative|proposed|expected|provisional)\b|التجديد|مبدئي", line)):
            continue
        start, end = read_period(line)
        if not start:
            match = DATE.match(line, part.end())
            if not match or len(list(DATE.finditer(line))) != 1:
                continue
            try:
                start = read_date(match)
            except ValueError:
                continue
        yield quote, start.isoformat(), end.isoformat() if end else ""


def find_extension(text: str, today: date) -> tuple[str, str] | None:
    """Return a confirmed application extension, never a renewal or event date."""
    found = {}
    for quote, line, _ in _passages(text):
        marker = EXTENSION.search(line)
        if not marker or UNCONFIRMED.search(line):
            continue
        if not re.search(r"applicat|apply|registration|submission|domand|candidatur|bewerb|заяв|регистраци|pályáz|التسجيل|التقديم|الطلبات|الترشح", line):
            continue
        if LOCAL.search(line) or ADMISSION.search(line) or re.search(r"maintenance|duration|renewal|nomination", line):
            continue
        tail = line[marker.end():] if "meghosszabbít" not in line else line
        dates = list(DATE.finditer(tail))
        if len(dates) != 1:
            continue
        try:
            end = read_date(dates[0])
        except ValueError:
            continue
        if abs(end.year - today.year) <= 1:
            found[end] = quote
    if len(found) == 1:
        end, quote = next(iter(found.items()))
        return quote, end.isoformat()
    return None


def other_deadlines(text: str) -> list[tuple[str, str, str]]:
    """Extract admission, nomination, file completion and funding cutoffs separately."""
    found = {}
    for quote, line, preceding in _passages(text):
        if EXTENSION.search(line) and not (LOCAL.search(line) or ADMISSION.search(line)):
            continue
        if not APPLICATION.search(line) and not COMPLETION.search(line) and not re.search(r"határid|срок|الترشيح|آخر موعد", line):
            continue
        if re.search(r"who (?:will )?take .*test|[?؟]|not (?:due|required)|admission software|"
                     r"withdraw|receive their degree|missing documents|former scholarship|graduation certificate", line):
            continue
        if COMPLETION.search(line):
            kind = "completion"
        elif LOCAL.search(line):
            if not re.search(r"applications?|apply|تقديم|الطلبات|التسجيل", line):
                continue
            if re.search(r"nominate|nominations|nominees|shortlist|إرسال الترشيحات|ترشيح الطلاب", line):
                continue
            kind = "local"
        elif ADMISSION.search(line):
            kind = "admission"
        elif FUNDING.search(line):
            kind = "funding"
        elif "submit" in line and FUNDING.search(preceding):
            kind = "funding"
        elif "submit" in line and ADMISSION.search(preceding):
            kind = "admission"
        else:
            continue
        dates = list(DATE.finditer(line))
        if len(dates) == 1:
            if not CUTOFF.search(line[:dates[0].start()]):
                continue
            try:
                end = read_date(dates[0])
            except ValueError:
                continue
        else:
            _, end = read_period(line)
        if end:
            found.setdefault((kind, end.isoformat()), quote)
    return [(kind, quote, end) for (kind, end), quote in found.items()]
