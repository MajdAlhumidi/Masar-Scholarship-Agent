"""Keep each document together and never import conditions from a past call."""

import re
from collections import defaultdict
from datetime import date
from urllib.parse import urldefrag


def cycle(text: str) -> int | None:
    for match in re.finditer(r"(?<!\d)(20\d\d)\s*[/_–-]\s*(20\d\d|\d\d)(?!\d)", text):
        start = int(match[1])
        if match[2] in {str(start + 1), str(start + 1)[-2:]}:
            return start
    return None


def intake_year(text: str) -> int | None:
    """Also recognise calls titled '2027 intake' without an academic year pair."""
    match = re.search(
        r"\b(?:intake|academic year|cohort|cycle|دفعة|دورة)[:\s]+(20\d\d)\b"
        r"|\b(20\d\d)\s+(?:intake|cohort|entry)\b", text[:3500], re.I,
    )
    return int(match[1] or match[2]) if match else cycle(text[:3500])


def current_sources(sources, today: date, question=""):
    """Apply a PDF's cover year to every page, including undated country lists."""
    requested = cycle(question)
    documents = defaultdict(list)
    for i, page in sources.items():
        if page.trusted:
            documents[urldefrag(page.url).url].append((i, page))
    by_group = defaultdict(list)
    for url, pages in documents.items():
        head = min((p for _, p in pages), key=lambda p: p.page)
        text = head.text[:3500]
        year = cycle(text) or cycle(url)
        if year and (year != requested if requested else year < today.year - 1):
            continue
        # A dated old landing page can carry a recent copyright in its footer.
        years = [int(n) for n in re.findall(r"(?<!\d)20\d\d(?!\d)", re.sub(r"©.*", "", text))]
        if not year and years and max(years) < (requested or today.year) - 1:
            continue
        by_group[head.program or head.group or url].append((year, pages))

    kept = {}
    for entries in by_group.values():
        newest = max((y or 0 for y, _ in entries))
        for year, pages in entries:
            if not year or year == newest:
                kept.update(pages)
    return kept
