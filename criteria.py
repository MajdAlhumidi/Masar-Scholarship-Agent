"""Extract short admission criteria from verified pages for one scholarship."""

import re
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from search import Source


FULL = re.compile(r"\bfull[ -](?:degree|time degree)\b|degree[ -]seeking applicants|درجة (?:علمية )?كاملة|полный курс обучения", re.I)
EXCHANGE = re.compile(
    r"(?<!incoming mobility )outgoing (?:students?|mobility|exchange)|exchange (?:programme?|students?)|partial \(exchange\) studies"
    r"|(?:Erasmus\+?.{0,45}mobilit[ày]|mobilità (?:per studio|internazionale)|contributi di mobilità)"
    r"|академической мобильности|по обмену|تبادل (?:أكاديمي|طلابي|دراسي)|إيراسموس للتنقل", re.I,
)
ENROLLED = re.compile(
    r"risultano iscritt[ie] [^.;]{1,140}nell.a\.a\. \d{4}/\d{4}, indipendentemente dal paese di cittadinanza"
    r"|(?:risultano|devono essere) iscritt[ie] [^.;]{1,130}"
    r"|(?:only (?:currently |already )?(?:enrolled|registered) students|"
    r"(?:applicants|students|candidates) (?:must|have to) (?:already |currently )?be (?:already |currently )?(?:enrolled|registered) (?:at|in))[^.;]{0,95}"
    r"|(?:(?:ال|لل)طلاب المسجلين (?:مسبقً?ا |حاليً?ا )?في|للمسجلين (?:حاليً?ا )?في|يشترط (?:أن يكون الطالب مسجلاً|التسجيل المسبق) في)[^.؛]{1,70}"
    r"|(?:только студенты|участники должны (?:обучаться в|являться студентами)|студенты, обучающиеся в)[^.;]{1,75}", re.I,
)
FUTURE_ENROLMENT = re.compile(
    r"(?:upon|after) (?:admission|acceptance|selection)|if selected|for the (?:academic )?year (?:of|.{0,45}for which)"
    r"|by the (?:start|beginning) of|عند (?:بدء الدراسة|القبول)|بعد القبول", re.I,
)


def student_scope(pages) -> tuple[str, object | None, str]:
    """An exchange option in a mixed degree call does not restrict the entire call."""
    pages = [p for p in pages if not getattr(p, "ocr", False)]

    def find(pattern):
        for page in pages:
            for match in pattern.finditer(page.text):
                if pattern is EXCHANGE:
                    left, right = context(page.text, *match.span())
                    if (re.match(r"s?\s+(?:are )?(?:excluded|excepted|not eligible)\b", right, re.I)
                            or re.search(r"(?:except for|excluding|previous|prior)\s+$", left, re.I)):
                        continue
                if pattern is ENROLLED:
                    left, right = context(page.text, *match.span())
                    if FUTURE_ENROLMENT.search(left + match[0] + right) and not re.search(
                            r"currently|already|مسبق|حالي", match[0], re.I):
                        continue
                return page, match[0]
        return None, ""

    degree, proof = find(FULL)
    exchange, exchange_proof = find(EXCHANGE)
    enrolled, quote = find(ENROLLED)
    if degree and exchange and not FULL.search(quote):
        return "degree", degree, proof
    if enrolled:
        return ("exchange" if exchange else "enrolled"), enrolled, quote
    if exchange:
        return "exchange", exchange, exchange_proof
    return ("degree", degree, proof) if degree else ("unknown", None, "")


AMOUNT = r"(?:[€£$]\s*\d[\d.,]*\d|\d[\d.,]*\d\s*(?:euros?|EUR|USD|GBP|AED|SAR|[€£$]|يورو|دولار|ريال|درهم))"
MONTHLY = re.compile(
    rf"(?:monthly (?:financial support|stipend|grant|allowance|scholarship)|(?:راتب|دعم|مخصص) شهري)"
    rf"(?: (?:of|amounting to|بقيمة|قدره))?[: (]+({AMOUNT})\)?"
    rf"|(?:stipend|grant|allowance|scholarship) (?:of )?({AMOUNT}) (?:per month|a month|monthly)", re.I,
)
REGIONAL_GRANT = re.compile(
    rf"for non[ -]European students:\s*({AMOUNT}) per month [\d ]*for European students:\s*({AMOUNT}) per month", re.I,
)
FULL_FUNDING = re.compile(r"(?:offers?|provides?) (?:a )?fully[- ]funded scholarships?\b", re.I)


def funding_scope(pages):
    """Full-degree study does not establish that living costs are paid."""
    for page in pages:
        if getattr(page, "ocr", False):
            continue
        text = page.text.casefold()
        if "does not fully cover all the living costs" in text:
            return page, "التمويل لا يغطي جميع تكاليف المعيشة"
        if "total waiver" in text and "partial waiver" in text and "tuition fee" in text:
            return page, "إعفاء كلي أو جزئي من الرسوم بحسب المنحة"
        if "coverage of scholarship partial scholarship" in text:
            return page, "تمويل جزئي"
        if "full or partial tuition fee coverage" in text:
            return page, "قد يشمل التمويل الرسوم الدراسية كليًا أو جزئيًا"
        if "scholarship" in text and (tiers := next(hits(REGIONAL_GRANT, page.text), None)):
            value = f"شهريًا حسب تصنيف الجهة، {tiers[1]} لغير الأوروبيين و{tiers[2]} للأوروبيين"
            if "only if" in text[tiers.end():tiers.end()+40]:
                value += " بشروط إضافية"
            if "living expenses only, not tuition fees" in text:
                value += ". للمعيشة فقط، ولا تشمل الرسوم الدراسية"
            return page, value
        for match in hits(MONTHLY, page.text):
            amount = match[1] or match[2]
            duration = re.match(r" for (two|\d+) (semesters?|months?|years?)\b", page.text[match.end():], re.I)
            value = f"{amount} شهريًا"
            if duration:
                value += (" لمدة فصلين دراسيين" if duration[0].lower() in {" for two semesters", " for 2 semesters"}
                          else f" — {duration[0].strip()}")
            return page, value
        if next(hits(FULL_FUNDING, text), None):
            return page, "منحة ممولة بالكامل بحسب إعلان الجهة المانحة"
    return None, ""


LEVELS = {
    "بكالوريوس": r"bachelor(?:['’]s|s)?|undergraduate|bsc|бакалавриат\w*|laurea triennale|بكالوريوس|إجازة",
    "ماجستير": r"masters?(?:['’]s)?|msc|(?-i:MS)|магистратур\w*|laurea magistrale|ماجستير",
    "دكتوراه": r"ph\.?d\.?|doctoral|doctorate|аспирантур\w*|dottorato|دكتوراه",
    "ما بعد الدكتوراه": r"post[ -]?doc(?:toral)?|ما بعد الدكتوراه",
}
LEVEL = re.compile(
    r"(?<![\w-])(?:ال|لل)?(?:" + "|".join(f"({p})" for p in LEVELS.values()) + r")(?!\w)", re.I
)
AGE = re.compile(
    r"(?:\baged?|\bage limit|العمر|السن|возраст|età)\s*[:–-]?\s*(?:من |от |between )?"
    r"\d{1,2}\s*(?:to|and|[-–—]|إلى|حتى|до)\s*\d{1,2}\b"
    r"|(?:between |من |от )?\d{1,2}\s*(?:and|to|[-–—]|إلى|до)\s*\d{1,2} (?:years (?:of age|old)|سنة|عامًا|лет)"
    r"|(?:under|no older than|younger than|maximum age(?: of)?|age limit|لا يتجاوز (?:العمر|عمره)|не старше)[: ]+\d{1,2}\b"
    r"|born (?:on or )?after [a-z]+ \d{1,2}(?:st|nd|rd|th)?,? \d{4}(?:,? except [\w ]{1,65})?", re.I,
)
SCORE = r"\d{1,3}(?:[.,]\d{1,2})?(?:\s*(?:/|out of)\s*\d+(?:[.,]\d+)?|\s*[%٪])?(?!\d)"
LETTER_GRADE = (
    r'(?:\boverall average(?: grade)?|\b(?:minimum |average |overall )?grade)\s+'
    r'(?:(?:of|at least|no less than|an overall average) )*'
    r'["“‘\x27]?(?-i:[A-F][+−-]?)["”’\x27]?'
    r'(?:,? or (?:an? )?equivalent(?: grade)?\b|(?=\s+(?:is )?required\b|[.,;:]|$))'
)
GRADE = re.compile(
    r"(?:(?:minimum |min\. )?(?:c?GPA|average grade|minimum grade|المعدل|معدل|media ponderata|средний балл)"
    r"(?:[: ]+(?:of|at least|no less than|minimum|must be|لا يقل عن|تراكمي|не менее|≥)){0,4}[: ]+"
    r"|(?:at least|minimum of) (?=\d{1,3}(?:[.,]\d{1,2})? GPA))" + SCORE + r"(?: GPA)?"
    r"|" + LETTER_GRADE, re.I,
)
SECTION_SCORE = (
    r"(?:,? (?:and )?(?:with )?(?:no (?:section|band|component) (?:score )?below \d+(?:[.,]\d+)?"
    r"|(?:a minimum of|at least) \d+(?:[.,]\d+)? (?:in|on) (?:each|the) "
    r"(?:written part|writing|reading|speaking|listening|section|component|band)))"
)
LANG_VALIDITY = re.compile(
    r"(?:test results?|(?:language )?test scores?|english proficiency test results?)"
    r" (?:must (?:not|never) be|not) older than (?:\d+|one|two|three) years?\b", re.I,
)
LANG = re.compile(
    r"\b(?:IELTS|TOEFL)\)?(?:[: ]+(?:iBT|Academic|an|overall|band|IELTS|score|of|at least|minimum)){0,8}"
    r"[: ]+\d{1,3}(?:[.,]\d+)?"
    r"(?: (?:on|in) the internet-based test(?: \(iBT\))?)?" + SECTION_SCORE + r"{0,3}"
    r"|(?:English|Italian|Russian|الإنجليزية|الإنكليزية|итальянский|английский|italiano|inglese)"
    r"(?:[ -](?:language|proficiency|skills|level|at least|at|of|minimum|livello|уровень|بمستوى)){0,5}[: (–-]+[ABC][12]\b"
    r"|\b[ABC][12](?:[ -]level)? (?:of |in )?(?:English|Italian|Russian)\b", re.I,
)
IGNORE = re.compile(
    r"\b(?:no|not|optional|examples?|recommended|average of admitted|maintain|renewal|waived|without|e\.g\.)\b"
    r"|اختياري|لا يشترط|مثال|للتجديد|غير مطلوب|لا يُشترط|معفى|لا يلزم", re.I,
)
EXCLUDED = re.compile(
    r"\b(?:not (?:eligible|open|accepted|allowed|available|covered|for|permitted)|cannot|can't|can not|"
    r"do not qualify|may not apply|ineligible|exclud\w*|except(?: for)?|does not (?:cover|include|accept)|"
    r"no (?:ph\.?d|doctoral|bachelor|master)|nicht (?:bewerben|zugelassen)|ausgeschlossen|"
    r"non (?:possono|ammess\w*)|не (?:могут|допускаются))\b"
    r"|لا (?:يحق|يمكن|تشمل|يشمل|تقبل|يقبل|يسمح|يُسمح)|غير (?:مؤهل|مشمول|متاح)|باستثناء|يستثنى|مستثنى", re.I,
)
PRIOR_DEGREE = re.compile(
    r"\b(?:hold|obtain|completed?|have|with|a valid|proof of|copy of|previous|earned|received|"
    r"حاصل|حاصلا|حاصلين|شهادة|يحمل)\b[^,]{0,30}$", re.I,
)
BOUNDARY = re.compile(
    r"(?<!e\.g)\.(?=\s|$)|[;؛!?؟•\n]|\b(?:but|however|whereas|while|لكن|ولكن|بينما)\b", re.I,
)


def context(text, start, end):
    """Keep both sides of a candidate, including a negation after its label."""
    before = BOUNDARY.split(text[max(0, start - 90):start])[-1]
    after = BOUNDARY.split(text[end:end + 95], maxsplit=1)[0]
    return before, after


def levels(text: str, excluded: set[str] | None = None) -> list[str]:
    """An existing degree is not necessarily an offered course."""
    names = tuple(LEVELS)
    stages = []
    for match in LEVEL.finditer(text):
        before, after = context(text, *match.span())
        stage = names[match.lastindex - 1]
        clause = before + match[0] + after
        if PRIOR_DEGREE.search(before):
            continue
        if EXCLUDED.search(clause):
            if excluded is not None:
                excluded.add(stage)
            continue
        if re.match(r" (?:degree )?(?:is |are )?(?:required|prerequisite|or equivalent|certificate|holders?)\b", after, re.I):
            continue
        if "laurea/laurea magistrale/dottorato" in clause.lower():
            return ["بكالوريوس", "ماجستير", "دكتوراه"]
        if re.search(r"levels of education\s+bachelor['’]s/specialist['’]s degree\s+master['’]s degree\s+phd\b",
                     clause, re.I):
            return ["بكالوريوس", "اختصاص", "ماجستير", "دكتوراه"]
        if (re.match(r"[ -](?:of (?:Science|Arts)|(?:degree )?(?:track|program|course|scholar|student|studies|applicant|level|admission|candidate))", after, re.I)
                or re.search(r"(?:study|access|for|to|level|degree|studies|برنامج|منح|مرحلة|طلاب|للتقديم|لدراسة)\b[^,]{0,22}$", before, re.I)
                or re.match(r"\s*[:–/]", after)):
            if stage == "ماجستير" and re.search(r"single[ -]cycle $", before, re.I):
                stage = "ماجستير متكامل"
            stages.append(stage)
    return list(dict.fromkeys(stages))


def hits(pattern, text):
    for match in pattern.finditer(text):
        prefix, suffix = context(text, *match.span())
        # A minimum for each section is part of the preceding test's score.
        if pattern is LANG:
            prefix = re.sub(SECTION_SCORE, "", prefix, flags=re.I)
        if IGNORE.search(prefix) or re.match(
                r"\s*(?:is |are )?(?:not (?:required|accepted|necessary)|optional|recommended|waived|غير مطلوب|اختياري)", suffix, re.I):
            continue
        if match[0].lower().startswith("under ") and not re.match(r" years", suffix, re.I) and not re.search(
                r"applicants?|candidates?|students?|must be|aged?", prefix, re.I):
            continue
        yield match


def age_limits(text: str) -> list[str]:
    if re.search(r"могут принимать участие [^.]{1,70}вне зависимости от возраста|regardless of age", text, re.I):
        return ["لا قيد عمري للمشاركة"]
    cutoff = re.search(r"applicants under (\d+) years old as of (\d+ [a-z]+ 20\d\d)\W+except\W+"
                       r"applicants applying for dance study programmes", text, re.I)
    if cutoff:
        return [f"{cutoff[1]} سنة على الأقل بحلول {cutoff[2]}، باستثناء برامج الرقص"]
    values = []
    for match in hits(AGE, text):
        # Track names may precede or follow the ages. Do not cross a sentence or a prior qualification.
        start, end = match.span()
        before = re.split(r"[.;!?؟]", text[max(0, start - 180):start])[-1]
        after = re.split(r"[.;!?؟]", text[end:end + 100])[0]
        stage = levels(before) or levels(after)
        value = match[0]
        bounds = re.findall(r"\d+", value)
        if len(bounds) == 2 and not value.lower().startswith("born"):
            if not 10 <= int(bounds[0]) <= int(bounds[1]) < 100:
                continue
            value = "–".join(bounds)
        values.append(f"{stage[0]} {value}" if len(stage) == 1 else value)
        if len(values) == 4:
            break
    return values


LANGUAGE_TERMS = (
    (r"meet the English language proficiency requirement for the [^.]{2,55}programme of your choice",
     "يُشترط إثبات مستوى الإنجليزية الذي يحدده البرنامج"),
    (r"meet the minimum language criteria set by the chosen Host Institution",
     "تحدّد الجامعة المستضيفة الحد الأدنى للغة حسب البرنامج"),
    (r"test in Russian as a foreign language in oral and written form", "اختبار شفهي وكتابي في اللغة الروسية"),
    (r"oral and written test to verify Russian language proficiency", "اختبار شفهي وكتابي في الروسية، يختلف المستوى حسب المسار"),
    (r"рабочими языками Олимпиады [^.]{0,65}русский и/или английский", "المسابقة بالروسية أو الإنجليزية أو كلتيهما"),
    (r"olympiad is held in Russian, English, French and Spanish", "المسابقة بالروسية أو الإنجليزية أو الفرنسية أو الإسبانية"),
    (r"livello minimo ([ABC][12]) della/e lingua/e", "على الأقل بلغة تقبلها الجهة المستضيفة"),
)
GENERAL_LANGUAGE = {value for _, value in LANGUAGE_TERMS[:2]}
HINT_TERMS = {
    "اللغة": r"proficiency|(?:language|lingua|langue) (?:level|requirement)|[ABC][12]\b|IELTS|TOEFL|إتقان|إثبات اللغة",
    "العمر": r"\bage\b|years old|born|возраст|età|éves|العمر|مواليد",
    "المعدل": r"GPA|grade|average|media|moyenne|балл|المعدل|átlag",
    "المرحلة": LEVEL.pattern,
}


def valid_hint(label, quote, page):
    if not (5 <= len(quote) <= 160 and re.search(HINT_TERMS[label], quote, re.I)):
        return False
    if re.search(r"https?://|www\.|@|[?؟]", quote, re.I) or page.text.count(quote) != 1:
        return False
    start = page.text.index(quote)
    left, right = context(page.text, start, start + len(quote))
    clause = left + quote + right
    if IGNORE.search(clause) or EXCLUDED.search(clause):
        return False
    if label == "المرحلة":
        # A clipped quote such as "PhD-Students" must pass the full sentence check.
        return bool(levels(clause)) and not PRIOR_DEGREE.search(left)
    if label == "المعدل":
        return bool(re.search(r"\d", quote) or re.search(LETTER_GRADE, quote, re.I))
    if label == "العمر":
        return bool(re.search(r"\d", quote))
    return True


def find_criteria(sources: list["Source"], hints=None) -> dict:
    """Extract requirements together with the page that supports them."""
    found = {}
    excluded = set()
    scope = None
    for source in sources:
        if getattr(source, "ocr", False):
            continue
        text = source.text
        if "العمر" not in found and (ages := age_limits(text)):
            found["العمر"] = ("، ".join(ages), source)
        limit = re.search(r"this Call for Applications? is for ([^.]{8,220}) only\.", text, re.I)
        stages = levels(text, excluded)
        if limit and re.fullmatch(r"(?:doctoral|ph\.?d\.?) (?:programmes?|studies)", limit[1], re.I):
            scope = ("دكتوراه فقط", source)
        elif limit and all(term in limit[1].lower() for term in ("bachelor", "one-tier master", "non-degree", "specialist")):
            scope = ("بكالوريوس، ماجستير، ماجستير متكامل، برامج دون درجة علمية وتدريب تخصصي", source)
        elif stages and ("المرحلة" not in found or len(stages) > len(found["المرحلة"][0].split("، "))):
            found["المرحلة"] = ("، ".join(stages), source)
        if "المعدل" not in found and (grade := next(hits(GRADE, text), None)):
            found["المعدل"] = (grade[0], source)
        if needs_language_details(found):
            value = language_scores(text)
            if value:
                found["اللغة"] = (value, source)
        if "اللغة" not in found:
            for pattern, value in LANGUAGE_TERMS:
                if match := re.search(pattern, text, re.I):
                    found["اللغة"] = ((match[1] + " " if match.groups() else "") + value, source)
                    break

    # The scope of this call takes precedence over a general programme list.
    if scope:
        found["المرحلة"] = scope
    elif excluded and "المرحلة" in found:
        names, source = found.pop("المرحلة")
        eligible = [name for name in names.split("، ") if name not in excluded]
        if eligible:
            found["المرحلة"] = ("، ".join(eligible), source)

    # The model may locate a clause in another language. Publish only the verified original.
    for key, label in (("age", "العمر"), ("grade", "المعدل"), ("language", "اللغة"), ("level", "المرحلة")):
        if label not in found and hints and key in hints:
            page, quote = hints[key]
            if key == "level" and excluded:
                continue
            if page in sources and not getattr(page, "ocr", False) and valid_hint(label, quote, page):
                found[label] = (quote, page)

    return found


def language_scores(text: str) -> str:
    matches = hits(LANG, text)
    first = next(matches, None)
    if not first:
        return ""
    value = re.sub(r"^(IELTS|TOEFL)\)", r"\1", first[0], flags=re.I)
    if other := next(matches, None):
        between = text[first.end():other.start()].strip().casefold()
        tests = {first[0][:5].lower(), other[0][:5].lower()}
        # Same list or table. A new heading or a separate track breaks the pair.
        explicit_alternative = between in {"or", "أو", "или", "o", "/"}
        if explicit_alternative or (
            tests == {"ielts", "toefl"} and re.fullmatch(
                r"[.,]?\s*(?:international english language testing system \(|"
                r"test of english as a foreign language \()?", between
            )
        ):
            value += (" أو " if explicit_alternative else "، ") + re.sub(
                r"^(IELTS|TOEFL)\)", r"\1", other[0], flags=re.I)
    if validity := LANG_VALIDITY.search(text):
        value += " · " + validity[0]
    return value


def needs_language_details(found: dict) -> bool:
    value, _ = found.get("اللغة", ("", None))
    return not value or value in GENERAL_LANGUAGE


def format_criteria(found: dict) -> list[str]:
    lines, missing = [], []
    for label in ("المرحلة", "العمر", "المعدل", "اللغة"):
        if label not in found:
            missing.append(label)
            continue
        value, source = found[label]
        page = f" · ص {source.page}" if source.page else ""
        url = source.url.removesuffix("?embed=1")
        lines.append(f'<a href="{escape(url)}">{label}{page}</a> — {escape(value)}')
    if missing:
        lines.append("لم يتسنّ تأكيد " + "، ".join(missing) + " من المصدر.")
    return lines


def criteria_lines(sources: list["Source"], hints=None) -> list[str]:
    return format_criteria(find_criteria(sources, hints))
