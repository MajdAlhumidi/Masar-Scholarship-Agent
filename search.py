"""Search discovers URLs. Only material read from an approved publisher is evidence."""

import asyncio
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date
from urllib.parse import urlsplit

import httpx
from langchain.tools import ToolRuntime, tool
from tavily import AsyncTavilyClient

from catalog import official_url, valid_url
from discovery import MAX_SEARCHES, discover
from documents import ERROR_PAGE, PDF_LINK, Document, read_document
from evidence import exact_passages
from freshness import current_sources, cycle
from ocr import read_image

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Source:
    title: str
    url: str
    text: str
    program: str = ""
    page: int = 0
    group: str = ""
    applications: tuple[tuple[str, str], ...] = ()
    ocr: bool = False
    domain: str = ""
    incomplete: bool = False
    documents: tuple[str, ...] = ()

    @property
    def trusted(self):
        return official_url(self.url, [self.domain] if self.domain else [])


@dataclass
class Research:
    """Public clients are shared, documents and identifiers belong to one question."""
    client: AsyncTavilyClient
    http: httpx.AsyncClient
    programs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    country: str = ""
    model: object = None
    domains: set[str] = field(default_factory=set)
    sources: dict[int, Source] = field(default_factory=dict)
    queries: set[str] = field(default_factory=set)
    visited: set[str] = field(default_factory=set)
    failures: int = 0
    extractions: int = 0
    images: int = 0
    question: str = ""
    notices: set[str] = field(default_factory=set)
    updates_checked: bool = False
    image_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(3))
    failed_pdfs: set[str] = field(default_factory=set)

    def allowed(self, url: str) -> bool:
        return official_url(url, self.domains)

    async def ocr(self, data: bytes) -> str:
        if not self.model:
            return ""
        async with self.image_slots:
            self.images += 1
            return await read_image(self.model, data)


# Send relevant passages to the model, keep the original page to check its answer.
SIGNALS = re.compile(
    r"\b(?:syria(?:n|ns)?|siria)\b|سوري|сири[ий]|جميع الجنسيات|all (?:nationalities|countries)"
    r"|(?:foreign (?:citizens|nationals)|any country)|not have italian citizenship"
    r"|(?:citizens? of (?:one of |the )?(?:the )?(?:following|\d+ countries))"
    r"|(?:registration (?:for|is|opens)|registration \(active\)|application period:)"
    r"|deadline|portfolio submission|النتائج النهائية|استقبال الطلبات|may be assigned within"
    r"|applications? (?:must|close|open)|последний срок|آخر موعد|eligibility requirements"
    r"|GPA|IELTS|TOEFL|English proficiency|CEFR|years of age|age limit|المعدل|العمر|شرط اللغة"
    r"|иностранны\w* граждан|заявок|регистраци|scadenza|international students|non-EU",
    re.I,
)
IMPORTANT = re.compile(
    r"syrian arab republic|SIRIA / SYRIA|السوريين|citizenship|вне зависимости от возраста"
    r"|indipendentemente dal paese|currently enrolled|risultano iscritt|not eligible|except syria"
    r"|extended to|продл[её]н|prorogata|تمديد|age limit|applicants under|nominate the applicant"
    r"|nationality|non[- ]EEA|nicht bewerben|cannot apply|غير مؤهل|application phase|at the latest", re.I,
)
NON_CALL = re.compile(r"brochure|info[-_ ]?day|factsheet|promo[-_ ]|flyer|leaflet|press[-_]kit", re.I)


def relevant_url(url: str, question: str) -> bool:
    """Reject obvious brochures and archived calls before spending OCR time."""
    year = cycle(url)
    requested = cycle(question)
    if year and (year != requested if requested else year < date.today().year - 1):
        return False
    return not (PDF_LINK.search(url) and NON_CALL.search(url))


def passages(text: str) -> str:
    if len(text) <= 1400:
        return text
    hits = list(IMPORTANT.finditer(text)) or list(SIGNALS.finditer(text))
    # Keep both eligibility and deadlines even on very long pages.
    windows = []
    for match in hits:
        start, end = max(0, match.start() - 170), match.end() + 390
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    snippets = [text[start:end] for start, end in windows]
    focus = " […] ".join(snippets) or text
    return focus if len(focus) <= 3000 else focus[:1700] + " […] " + focus[-1250:]


async def extract_page(research: Research, url: str) -> Document | None:
    """Bounded Tavily Extract fallback for unreachable official HTML pages."""
    if research.extractions >= 3 or not research.allowed(url):
        return None
    research.extractions += 1
    try:
        response = await research.client.extract(urls=[url], format="markdown", timeout=9)
        for result in response["results"]:
            text = " ".join((result.get("raw_content") or "").split())
            if result.get("url") == url and 100 <= len(text) <= 500_000 and not ERROR_PAGE.match(text):
                # Preserve the publisher's anchor URLs while keeping evidence readable.
                pattern = re.compile(r"\[([^\]]{1,180})\]\((https://[^\s)]{1,1500})\)")
                links = [(title, u) for title, u in pattern.findall(text) if research.allowed(u)]
                pdfs = [u for _, u in links if PDF_LINK.search(u)]
                text = re.sub(r"[*#]+", "", pattern.sub(r"\1", text))
                return Document(url, [" ".join(text.split())], False, pdfs[:8], links[:100])
    except Exception as error:
        logger.warning("Extract failed (%s)", type(error).__name__)
    return None


def document_pages(doc: Document, *, title="", program="", group="", domains=()):
    """Keep page citations intact for both first-pass and follow-up reading."""
    host = urlsplit(doc.url).hostname
    domain = next((d for d in domains if host == d or host.endswith("." + d)), "")
    for number, text in enumerate(doc.pages, 1):
        page = number if doc.pdf else 0
        url = f"{doc.url}#page={page}" if page else doc.url
        yield Source(title or host, url, text, program, page, group or doc.url,
                     tuple(doc.applications), number in doc.ocr_pages, domain, doc.incomplete,
                     tuple(doc.links))


async def verify_sources(research: Research, urls: dict[str, str], *, follow_pdf=False,
                         titles=None, parents=None) -> list[dict]:
    """Retain every accepted page. Only model input has a per-document budget."""
    fresh = {u: p for u, p in urls.items() if u not in research.visited
             and research.allowed(u) and relevant_url(u, research.question)}
    research.visited.update(fresh)
    docs = await asyncio.gather(*(
        read_document(research.http, url, research.allowed, fallback=lambda u: extract_page(research, u),
                      ocr=research.ocr if research.model else None)
        for url in fresh
    ))
    results, pdfs, roots, details = [], {}, {}, {}
    for (url, program), doc in zip(fresh.items(), docs):
        if not doc:
            if PDF_LINK.search(url) or "/contents/content/" in url:
                research.failed_pdfs.add(program or (parents or {}).get(url, url))
            continue
        group = program or (parents or {}).get(url, doc.url)
        # Some admissions pages link to a separate scholarship calendar and conditions.
        if follow_pdf:
            for label, href in doc.applications:
                if (href not in research.visited and urlsplit(href).hostname == urlsplit(doc.url).hostname
                        and re.search(r"government scholarship|scholarships for .*non.eu|merit.based scholarships", label, re.I)):
                    details[href] = program
                    roots[href] = group
                    break
        for link in sorted(doc.links, key=lambda u: not re.search(r"scholar|call|grant|bando|rules|bors", u, re.I)):
            if (link not in research.visited and len(pdfs) < 2 and relevant_url(link, research.question)
                    and not re.search(r"privacy|cookie|gdpr|annual.report|logo", link, re.I)):
                pdfs[link] = program
                roots[link] = group
        snippets = []
        next_id = max(research.sources, default=0) + 1
        titles_by_url = titles or {}
        pages = document_pages(doc, title=program or titles_by_url.get(url) or titles_by_url.get(group, ""),
                               program=program, group=group, domains=research.domains)
        for idx, source in enumerate(pages, next_id):
            research.sources[idx] = source
            text = source.text
            priority = 0 if IMPORTANT.search(text) else 1 if source.page <= 1 else 2
            if text and (priority < 2 or SIGNALS.search(text)):
                short = exact_passages(text)
                evidence = " […] ".join(short) if short else passages(text)
                snippets.append((priority, {"id": idx, "program": program, "title": source.title, "url": source.url,
                                            "ocr": source.ocr, "text": evidence[:800 if source.page else 2000]}))
        remaining = 4800
        for _, snippet in sorted(snippets, key=lambda pair: pair[0]):
            if remaining < 100:
                break
            snippet["text"] = snippet["text"][:remaining]
            remaining -= len(snippet["text"]) + 120
            results.append(snippet)
    if follow_pdf and (pdfs or details):
        extra = dict(list((details | pdfs).items())[:3])
        results.extend(await verify_sources(research, extra, titles=titles, parents=roots))
    return results


def verified_evidence(research, results):
    valid = current_sources(research.sources, date.today(), research.question)
    return [row for row in results if row["id"] in valid]


def pair_notices(research):
    """A separate announcement needs the same issuer, programme and call year."""
    main = {}
    for p in research.sources.values():
        if p.url.split("#")[0] not in research.notices and p.page <= 1:
            main.setdefault(p.group, []).append(p)
    for idx, p in list(research.sources.items()):
        if p.program or p.url.split("#")[0] not in research.notices:
            continue
        year = cycle(p.text) or cycle(p.url)
        matches = []
        for pages in main.values():
            root = pages[0]
            domain = root.domain or urlsplit(root.url).hostname.removeprefix("www.")
            host = urlsplit(p.url).hostname
            if not year or not (host == domain or host.endswith("." + domain)):
                continue
            if not any(year == (cycle(s.text[:3500]) or cycle(s.url)) for s in pages):
                continue
            name = (root.program or root.title).split(" · ")[0].casefold()
            name = re.split(r"\s+(?:20\d\d|[|–—])", name)[0].strip()
            if len(name.split()) >= 2 and name in p.text.casefold() and name in root.text.casefold():
                matches.append(root)
        if len(matches) == 1:
            root = matches[0]
            research.sources[idx] = replace(p, group=root.group, program=root.program)
        else:
            del research.sources[idx]


async def search_pages(research: Research, query: str) -> list[dict]:
    found = await discover(research, query)
    # Spread downloads across universities. A single search engine result is never proof.
    selected, hosts = {}, set()
    for url in sorted(found, key=lambda u: not re.search(r"scholar|olympiad|bando|borse|grant|олимпиад", u + found[u], re.I)):
        if url in research.visited or url in research.notices or not relevant_url(url, research.question):
            continue
        host = urlsplit(url).hostname
        if host in hosts and len(found) > 5:
            continue
        hosts.add(host)
        selected[url] = ""
        if len(selected) >= (6 if research.country else 4):
            break
    updates = {u: "" for u in found if u in research.notices and u not in research.visited}
    results, _ = await asyncio.gather(
        verify_sources(research, selected, follow_pdf=True, titles=found),
        verify_sources(research, dict(list(updates.items())[:3]), titles=found),
    )
    return results


@tool
async def search_web(query: str, runtime: ToolRuntime[Research]) -> dict:
    """Search Tavily and verify original official pages and PDFs. One short query per call."""
    research = runtime.context
    query = " ".join(query.split())[:300]
    if len(research.queries) >= MAX_SEARCHES:
        return {"error": "Search limit reached. Finish using existing sources."}
    if not query or query.casefold() in research.queries:
        return {"error": "Empty or duplicate search. Use earlier results."}

    first = not research.queries
    seeds = {url: name for name, links in research.programs.items() for url in links} if first else {}
    known, fresh = await asyncio.gather(
        verify_sources(research, seeds), search_pages(research, query)
    )
    pair_notices(research)
    return {"sources": verified_evidence(research, fresh + known),
            "searches_left": MAX_SEARCHES - len(research.queries)}
