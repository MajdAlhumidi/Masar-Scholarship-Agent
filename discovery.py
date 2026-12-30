"""Discover programmes with Tavily. Match unfamiliar university domains against ROR."""

import asyncio
import logging
import re
from datetime import date
from urllib.parse import urldefrag, urlsplit

import httpx

from catalog import official_url, valid_url
from countries import country_for, country_name
from freshness import cycle

MAX_SEARCHES = 4
logger = logging.getLogger("search")

# Hints for a second, independent search. The first search has no domain restriction.
UNIVERSITIES = {
    "RU": "hse.ru spbu.ru itmo.ru tpu.ru urfu.ru innopolis.university mipt.ru skoltech.ru "
          "msu.ru kpfu.ru misis.ru spbstu.ru mephi.ru nsu.ru",
    "IT": "polimi.it unibo.it unibocconi.it luiss.it unive.it polito.it unito.it unitn.it "
          "unimi.it unicatt.it unipv.it unical.it unifi.it unipi.it sapienza.it",
    "HU": "elte.hu unideb.hu uni-mate.hu semmelweis.hu u-szeged.hu uni-corvinus.hu "
          "pte.hu bme.hu stipendiumhungaricum.hu",
    "DE": "daad.de uni-trier.de uni-bonn.de tum.de uni-heidelberg.de boell.de",
    "NL": "ru.nl utwente.nl maastrichtuniversity.nl rug.nl studyinnl.org vu.nl",
    "SA": "kaust.edu.sa kfupm.edu.sa ksu.edu.sa moe.gov.sa kau.edu.sa",
    "AE": "mbzuai.ac.ae aus.edu ku.ac.ae uaeu.ac.ae sharjah.ac.ae",
}


def country_query(country, year, *, retry=False):
    """Start with an open search. An empty result gets a different search strategy."""
    name = country_name(country)
    if retry:
        return f'site:.{country.lower() if country != "GB" else "uk"} "scholarships" international students apply university funding {year}'
    return {
        "RU": f"олимпиады для иностранных граждан {year} регистрация бесплатное обучение университет квота {year}",
        "IT": f"borse di studio studenti internazionali {year}/{year+1} bando università scholarship non-EU",
        "DE": f"Stipendien für internationale Studierende {year} Universität Bewerbungsfrist Förderung",
        "HU": f"Hungary university scholarships Syrian applicants full degree {year}/{year+1} Stipendium Hungaricum",
    }.get(country, f'{name} university scholarships for international students {year}/{year+1} application deadline eligibility')


async def university_domains(http, urls, country="") -> set[str]:
    """One batched request using only candidate domains. Never accept a fuzzy match."""
    names = set()
    for url in urls:
        if official_url(url) or not valid_url(url):
            continue
        host = urlsplit(url).hostname
        if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host):
            parts = host.split(".")
            names.update(".".join(parts[-n:]) for n in (2, 3))
    if not names:
        return set()
    terms = " OR ".join(f'"{name}"' for name in sorted(names) if len(name) <= 100)
    try:
        response = await http.get("https://api.ror.org/v2/organizations",
                                  params={"query.advanced": f"domains:({terms})"}, timeout=5)
        response.raise_for_status()
        verified = set()
        for org in response.json()["items"]:
            if org["status"] != "active" or not {"education", "government"}.intersection(org["types"]):
                continue
            if country and not any(loc["geonames_details"]["country_code"] == country for loc in org["locations"]):
                continue
            verified.update(names.intersection(org["domains"]))
        return verified
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return set()


async def lookup(research, query: str, *, timeout=12, max_results=9, **options):
    """Share the search budget between discovery and verification."""
    key = query.casefold()
    if len(research.queries) >= MAX_SEARCHES or key in research.queries:
        return []
    research.queries.add(key)
    try:
        data = await research.client.search(query=query, search_depth="basic", max_results=max_results,
                                            include_answer=False, timeout=timeout, **options)
        return data.get("results", [])[:max_results]
    except Exception as error:
        research.failures += 1
        logger.warning("Tavily failed (%s)", type(error).__name__)
        return []


async def discover(research, query: str) -> dict[str, str]:
    """Keep only verified URLs. Search-result text is never used to answer."""
    calls = [lookup(research, query)]
    country = research.country
    year = date.today().year + (date.today().month >= 8)
    if country and not research.queries:
        focused = {
            "IT": f"{year}/{year+1} applications scholarships undergraduate non-EU nationals "
                  f"bachelor's degree {year} non-schengen students",
            "RU": f'Russian government scholarship "{year}/{year+1}" foreign citizens '
                  f'Open International Olympiads deadline for applications {year}',
            "HU": f"university scholarship for foreign citizens {year} full tuition grant registration "
                  f"{year} international applicants",
        }.get(country, f'{country_name(country)} university grants fellowships international applicants '
                       f'all nationalities tuition funding apply {year}')
        domains = UNIVERSITIES.get(country, "").split()
        calls.append(lookup(research, focused, **({"include_domains": domains} if domains else {})))

    # Search for corrections concurrently. Results have to pass document checks too.
    if not research.updates_checked and (country or research.programs or re.search(r"20\d\d", query)):
        research.updates_checked = True
        term = {
            "HU": "Hungary Stipendium Hungaricum scholarship application deadline extended",
            "RU": "олимпиада для иностранных граждан продлён срок регистрации Russia scholarship deadline extended",
            "IT": "proroga scadenza borse di studio internazionali Italy scholarship deadline extended",
        }.get(country, (country_name(country) + " scholarship" if country else query[:180])
                       + " application deadline extended")
        calls.append(lookup(research, f"{term} {year}"))

    candidates, priority = {}, {}
    target = cycle(research.question) or year
    for results in reversed(await asyncio.gather(*calls)):
        for row in results:
            url = (row.get("url") or "").strip()
            if valid_url(url):
                url = urldefrag(url).url
                candidates[url] = (row.get("title") or "")[:150]
                # A snippet can order downloads. It never supplies evidence.
                hint = cycle(candidates[url] + " " + (row.get("content") or "")[:800])
                priority[url] = 0 if hint == target else 1 if hint is None else 2
                if re.search(r"exten[ds]|prorog|продл[её]|تمديد|meghosszabb", url + candidates[url], re.I):
                    research.notices.add(url)
    research.domains.update(await university_domains(research.http, candidates, country))
    return {u: candidates[u] for u in sorted(candidates, key=priority.get) if research.allowed(u)}
