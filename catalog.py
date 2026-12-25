"""Reviewed starting points. Always fetch the current text before using a link."""

import re
from urllib.parse import urlsplit

# Known publishers. Universities outside this list are checked against ROR at search time.
PUBLISHERS = (
    "rudn.ru", "od.globaluni.ru", "studyinrussia.ru", "rs.gov.ru", "en.misis.ru", "english.spbstu.ru", "sodrujestvo.org",
    "esteri.it", "unipd.it", "unibo.it", "unimi.it", "polimi.it", "uniroma1.it",
    "hse.ru", "luiss.it", "unitus.it",
    "uni-trier.de", "uni-bonn.de", "ru.nl", "kaust.edu.sa", "ku.ac.ae",
    "turkiyeburslari.gov.tr", "daad.de", "chevening.org", "europa.eu", "campusfrance.org",
    "studyinhungary.hu", "stipendiumhungaricum.hu", "studyinjapan.go.jp", "mext.go.jp",
    "educanada.ca", "studyinkorea.go.kr", "studyinaustralia.gov.au", "australiaawards.gov.au",
)

RUSSIA = {
    "RUDN": (
        "https://olymp.rudn.ru/eng/guide",
        "https://olymp.rudn.ru/eng/useful",
        "https://olymp.rudn.ru/eng/main",
    ),
    "HSE · أولمبياد سانت بطرسبرغ": (
        "https://spb.hse.ru/admissions/undergraduate-apply/statefundedplaces",
        "https://spb.hse.ru/mirror/pubs/share/1221060199.pdf",
    ),
    "Open Doors": (
        "https://od.globaluni.ru/rules",
        "https://en.misis.ru/applicants/scholarships/opendoors/",
        "https://english.spbstu.ru/media/news/international_activities/anniversary-season-of-the-open-doors-russian-scholarship-project-kicks-off-polytech-welcomes-talente/",
    ),
    "الحصة الحكومية الروسية": (
        "https://t.me/russian_house_syria/5285?embed=1",
        "https://t.me/russian_house_syria/5325?embed=1",
        "https://t.me/russian_house_syria/5398?embed=1",
        "https://t.me/russian_house_syria/5399?embed=1",
    ),
}
ITALY = {
    "Luiss · منح القبول خارج الاتحاد الأوروبي وشنغن": (
        "https://www.luiss.it/en/university/bandi/call-applications-50-scholarships-students-non-eu-or-non-schengen-citizenship-admitted-through-extra-eu-admission-procedure-first-year-bachelors-degree-or-single-cycle-masters-degree-programme-20272028-ay",
        "https://www.luiss.it/en/orientation-and-admissions/admission-procedures/admission-bachelors-and-masters-degree-programs-law/extra-euextra-schengen-students/admission-test-bachelors-degree-programmes-and-single-cycle-masters-degree-programmes-law-extra-euextra-schengen-students",
    ),
    "Padua International Excellence": (
        "https://wwwassets.unipd.it/sites/default/files/2026-12/Avviso-di-selezione_ENG_27-28.pdf",
        "https://wwwassets.unipd.it/sites/default/files/2026-12/Final%20results_unlimited%20access%20degree%20programmes%20A.Y.%2027-28.docx_6.pdf",
        "https://www.unipd.it/en/studiare-inglese-come-fare-domanda",
    ),
    "MAECI": (
        "https://www.esteri.it/wp-content/uploads/2026/03/Elenco-dei-paesi-ammissibili-List-of-eligible-countries.pdf",
    ),
    "Invest Your Talent in Italy": (
        "https://investyourtalent.esteri.it/SitoIYT/EN/current-call",
        "https://investyourtalent.esteri.it/SitoIYT/EN/frequently-asked-questions",
    ),
}
HUNGARY = {
    "Stipendium Hungaricum": (
        "https://apply.stipendiumhungaricum.hu/contents/content/18-call-applications---babsc-mamsc",
        "https://stipendiumhungaricum.hu/partners/?partner=syria",
        "https://apply.stipendiumhungaricum.hu/news/new/142-application-deadline-extended-1-february-2027-important-updates-applicants",
    ),
    "Stipendium Hungaricum · الدكتوراه": (
        "https://apply.stipendiumhungaricum.hu/contents/content/19-call-applications---doctoral",
    ),
}

# Optional starting points only. No dates, decisions or reserved result slots.
SUPPLEMENTS = {
    "DE": {
        "AFEPA · ماجستير السياسات الزراعية والغذائية والبيئية": (
            "https://www.ilr1.uni-bonn.de/afepa/en/application",
        ),
    },
    "NL": {
        "Radboud Scholarship Programme": (
            "https://www.ru.nl/en/education/scholarships/radboud-scholarship-programme",
        ),
    },
    "SA": {
        "KAUST Fellowship": (
            "https://admissions.kaust.edu.sa/info-and-contact/faqs",
            "https://admissions.kaust.edu.sa/how-to-apply/admission-timelines",
        ),
    },
    "AE": {
        "جامعة خليفة · منح الدراسات العليا": (
            "https://www.ku.ac.ae/scholarships-postgraduate/",
            "https://www.ku.ac.ae/postgraduate-admissions",
        ),
    },
}
TRIER = {
    "Deutschlandstipendium · جامعة تريير": (
        "https://www.uni-trier.de/fileadmin/organisation/Deutschlandstipendium/How_to_apply_for_the_DeuStip_2026.pdf",
    ),
}

ALIASES = {
    "Deutschlandstipendium · جامعة تريير": r"trier|تريير|ترير",
    "AFEPA · ماجستير السياسات الزراعية والغذائية والبيئية": r"\bafepa\b",
    "Radboud Scholarship Programme": r"radboud|رادبود",
    "KAUST Fellowship": r"\bkaust\b|كاوست",
    "جامعة خليفة · منح الدراسات العليا": r"جامعة خليفة|khalifa university",
    "Stipendium Hungaricum": r"المنحة (?:الحكومية )?(?:المجرية|الهنغارية)|stipendium hungaricum",
    "HSE · أولمبياد سانت بطرسبرغ": r"\bhse\b",
    "Luiss · منح القبول خارج الاتحاد الأوروبي وشنغن": r"\bluiss\b|لويس",
    "RUDN": r"\brudn\b|رودن",
    "Open Doors": r"open doors|اوبن دورز",
    "الحصة الحكومية الروسية": r"الحصة (?:الحكومية )?الروسية|الحكومة الروسية",
    "Padua International Excellence": r"padua|padova|بادو[اف]",
    "MAECI": r"\bmaeci\b|الحكومة الايطالية",
    "Invest Your Talent in Italy": r"invest your talent|\biyt\b",
}


def programs_for(question: str) -> dict[str, tuple[str, ...]]:
    """Keep open-ended questions and named programmes distinct."""
    q = question.casefold().replace("إ", "ا").strip(" .!؟?")
    available = RUSSIA | ITALY | HUNGARY | TRIER
    for extra in SUPPLEMENTS.values():
        available.update(extra)
    selected = {name: links for name, links in available.items()
                if name.casefold() in q or (name in ALIASES and re.search(ALIASES[name], q))}
    if "Stipendium Hungaricum" in selected and re.search(r"دكتوراه|دكتورا|ph\.?d|doctoral", q):
        del selected["Stipendium Hungaricum"]
        selected.update({n: links for n, links in HUNGARY.items() if "الدكتوراه" in n})
    return selected


def valid_url(url: str) -> bool:
    if len(url) > 1500 or re.search(r'[\s<>"\\\x00-\x1f]', url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (parts.scheme == "https" and parts.port in (443, None)
                and parts.username is None and "." in host)
    except ValueError:
        return False


def official_url(url: str, verified=()) -> bool:
    if not valid_url(url):
        return False
    host = urlsplit(url).hostname
    if host == "t.me":
        return url in RUSSIA.get("الحصة الحكومية الروسية", ())
    return any(host == domain or host.endswith("." + domain) for domain in (*PUBLISHERS, *verified))
