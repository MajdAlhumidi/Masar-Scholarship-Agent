"""Find supporting pages for a scholarship already selected for the reply."""

import asyncio
import re
from urllib.parse import urldefrag, urlsplit

from catalog import PUBLISHERS
from discovery import MAX_SEARCHES, lookup
from documents import read_document
from freshness import cycle, intake_year
from search import Source, document_pages, relevant_url

TERMS = {
    "grade": r"admission|entry requirements|eligib|minimum grade|academic requirements|requisiti|zulassung|поступлен|شروط|المعدل",
    "language": r"admission|language|english|entry requirements|ielts|toefl|lingua|язык|اللغة|شروط القبول",
    "opening": r"calendar|application periods?|registration|deadlines?|timeline|opening|scadenza|регистрац|(?:بدء|موعد|فتح) التقديم",
    "application": r"how to apply|application guide|instructions for applicants|application and admission|كيفية التقديم|دليل التقديم",
}
GUIDE = re.compile(
    r"handbook|call[-_ ]for[-_ ]applications|applicant.guide|admission.rules|bando|avviso|regulations|"
    r"bewerbung|правила|положен|دليل|شروط التقديم", re.I,
)
GENERIC_PATHS = set(
    "admission admissions apply application applications download education en faq funding graduate international "
    "master masters media news programme programmes scholarships staff students study undergraduate university".split()
)
GENERIC_TITLES = {"application", "admission", "application admission", "scholarship", "scholarships", "financial aid"}


def _words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _contains(text: str, title: str) -> bool:
    return bool(title) and f" {_words(title)} " in f" {_words(text)} "


def _names(pages: list[Source]) -> list[str]:
    names = []
    for page in pages:
        for title in (page.program, page.title):
            for part in re.split(r"\s+[·—–|]\s+|:\s+", title):
                part = re.sub(r"\s+20\d\d.*$", "", part).strip()
                clean = _words(part)
                if (4 <= len(clean) <= 120 and clean not in GENERIC_TITLES and part not in names
                        and _contains(page.text[:3500] + " " + urlsplit(page.url).path, part)):
                    names.append(part)
    return names


def _section(url: str) -> tuple[str, ...]:
    parts = urlsplit(url).path.casefold().strip("/").split("/")[:-1]
    return tuple(part for part in parts if len(part) > 3 and part not in GENERIC_PATHS)


def _edition(page: Source) -> int | None:
    return intake_year(page.text) or cycle(page.url) or intake_year(page.url)


def same_call_year(source: Source, pages: list[Source], question: str) -> int | None:
    return cycle(question) or _edition(source) or next((y for p in pages if (y := _edition(p))), None)


class OfficialDetails:
    def __init__(self, research, source: Source, pages: list[Source], year: int | None):
        self.research = research
        self.source = source
        self.year = year
        self.names = _names(pages)
        host = urlsplit(source.url).hostname.removeprefix("www.")
        self.domain = source.domain or next((d for d in PUBLISHERS if host == d or host.endswith("." + d)), host)
        self.section = _section(source.url)
        self.seen = {urldefrag(p.url).url for p in pages}
        self.existing = {}
        for page in research.sources.values():
            self.existing.setdefault(urldefrag(page.url).url, []).append(page)

    def allows(self, url: str) -> bool:
        if not self.research.allowed(url):
            return False
        host = urlsplit(url).hostname
        return host == self.domain or host.endswith("." + self.domain)

    def can_read(self, url: str) -> bool:
        edition = cycle(url)
        return (not (self.year and edition and edition != self.year)
                and self.allows(url) and url not in self.seen and relevant_url(url, self.research.question)
                and (url not in self.research.visited or url in self.existing))

    def matches(self, pages: list[Source], *, linked: bool) -> bool:
        if not pages or pages[0].incomplete or not self.allows(pages[0].url):
            return False
        head = pages[0]
        if self.source.program and head.program and self.source.program != head.program:
            return False
        if edition := _edition(head):
            if self.year and edition != self.year:
                return False
        lead = head.text[:3500] + " " + urlsplit(head.url).path
        same_section = bool(self.section) and _section(head.url) == self.section
        if any(_contains(lead, name) for name in self.names
               if linked or same_section or len(_words(name).split()) >= 2):
            return True
        return linked and same_section

    def loaded(self) -> list[Source]:
        """Reuse matching documents from discovery, including when search is exhausted."""
        urls = [url for url, pages in self.existing.items()
                if self.can_read(url) and self.matches(pages, linked=False)][:2]
        self.seen.update(urls)
        return [page for url in urls for page in self.existing[url]]

    async def read(self, urls, *, linked: bool) -> list[Source]:
        async def load(url):
            if url in self.existing:
                pages = self.existing[url]
            else:
                doc = await read_document(self.research.http, url, self.allows)
                if not doc:
                    return []
                pages = list(document_pages(doc, domains=self.research.domains))
            self.seen.update(urldefrag(page.url).url for page in pages)
            return pages if self.matches(pages, linked=linked) else []

        urls = [url for url in dict.fromkeys(urls) if self.can_read(url)][:2]
        self.seen.update(urls)
        return [page for pages in await asyncio.gather(*(load(url) for url in urls)) for page in pages]

    async def linked(self, pages: list[Source], gaps: set[str]) -> list[Source]:
        details = re.compile("|".join(TERMS[key] for key in gaps), re.I)
        candidates = {}
        for page in pages:
            for label, url in page.applications:
                if details.search(label) or GUIDE.search(label):
                    candidates[urldefrag(url).url] = 0 if details.search(label) else 1
            for url in page.documents:
                if GUIDE.search(url) or details.search(url.replace("-", " ")):
                    candidates.setdefault(urldefrag(url).url, 1)
        return await self.read(sorted(candidates, key=candidates.get), linked=True)

    async def search(self, gaps: set[str]) -> list[Source]:
        if not self.names or len(self.research.queries) >= MAX_SEARCHES:
            return []
        terms = {"grade": "minimum grade GPA", "language": "language requirements IELTS",
                 "opening": "application opening date", "application": "application portal"}
        query = " ".join([self.names[0], str(self.year or ""), *(terms[k] for k in sorted(gaps))]).strip()
        rows = await lookup(self.research, query, timeout=4, max_results=5, include_domains=[self.domain])
        urls = [urldefrag(row["url"]).url for row in rows
                if isinstance(row.get("url"), str) and self.allows(row["url"])]
        return await self.read(urls, linked=False)
