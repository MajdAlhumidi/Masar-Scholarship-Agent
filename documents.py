"""Download public scholarship documents from explicitly approved sources."""

import asyncio
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser

import httpx
import pymupdf

MAX_BYTES = 8 * 1024 * 1024
MAX_PAGES = 100
MAX_CHARS = 1_000_000
MAX_REDIRECTS = 3
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 12_000_000
OCR_BATCH = 3
OCR_SECONDS = 30
POSTER = re.compile(
    r"scholarship|admission|applicat|announcement|deadline|poster|bando|стипенд|приём|منح|إعلان|تقديم", re.I
)
# PyMuPDF must never parse two documents in parallel threads.
PDF_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf")
HUNGARY_CALL = (
    r"^https://apply\.stipendiumhungaricum\.hu/contents/content/"
    r"(?:18-call-applications---babsc-mamsc|19-call-applications---doctoral)$"
)
PDF_LINK = re.compile(r"\.pdf(?:$|[?&])|/scaricafilebando(?:$|[/?])|" + HUNGARY_CALL, re.I)
ERROR_PAGE = re.compile(
    r"^(?:40[134]|5\d\d|access denied|forbidden|page not found|just a moment|"
    r"verify you are human|attention required|service unavailable)\b", re.I
)


@dataclass
class Document:
    url: str
    pages: list[str]
    pdf: bool
    links: list[str] = field(default_factory=list)
    applications: list[tuple[str, str]] = field(default_factory=list)
    ocr_pages: set[int] = field(default_factory=set)
    incomplete: bool = False


def read_pdf(data: bytes, scans: list[int] | None = None) -> list[str]:
    """Extract every page, retaining just the numbers of pages that need OCR."""
    if len(data) > MAX_BYTES:
        return []
    pages = []
    size = 0
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or pdf.page_count > MAX_PAGES:
                return []
            for page in pdf:
                text = " ".join(page.get_text().replace("\u200b", "").replace("\u00ad", "").split())
                size += len(text)
                if size > MAX_CHARS:
                    return []
                pages.append(text)
                if scans is not None:
                    # A page number or a header can be selectable even on a scan.
                    for image in page.get_image_info():
                        area = pymupdf.Rect(image["bbox"]).get_area()
                        if area >= page.rect.get_area() * 0.35 or (not text and area > 0):
                            scans.append(len(pages))
                            break
    except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase):
        return []
    return pages if any(pages) or scans else []


def _render_batch(data: bytes, numbers: list[int]) -> list[bytes]:
    """Keep PyMuPDF objects in its worker; never hold a whole book of bitmaps."""
    images = []
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        for number in numbers:
            image = b""
            try:
                page = pdf[number - 1]
                if sum(i["width"] * i["height"] for i in page.get_image_info()) <= MAX_PIXELS:
                    zoom = 1800 / max(1, page.rect.width, page.rect.height)
                    image = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=85)
            except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase):
                pass  # Retain selectable text and signal an incomplete scan below.
            images.append(image if len(image) <= MAX_IMAGE_BYTES else b"")
    return images


async def _recognize(doc: Document, number: int, image: bytes, ocr) -> None:
    try:
        text = (await ocr(image)).strip() if ocr and image and len(image) <= MAX_IMAGE_BYTES else ""
    except Exception:
        text = ""
    if not text or sum(map(len, doc.pages)) + len(text) + 1 > MAX_CHARS:
        doc.incomplete = True
        return
    doc.pages[number - 1] = (doc.pages[number - 1] + " " + text).strip()
    doc.ocr_pages.add(number)


async def _scan_pdf(doc, data, scans, ocr):
    if not ocr:
        doc.incomplete = bool(scans)
        return
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(OCR_SECONDS):
            for offset in range(0, len(scans), OCR_BATCH):
                numbers = scans[offset:offset + OCR_BATCH]
                images = await loop.run_in_executor(PDF_WORKER, _render_batch, data, numbers)
                await asyncio.gather(*(_recognize(doc, n, image, ocr) for n, image in zip(numbers, images)))
    except TimeoutError:
        doc.incomplete = True


class _Page(HTMLParser):
    VOID = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self, base: httpx.URL, is_allowed: Callable[[str], bool]):
        super().__init__()
        self.base = base
        self.is_allowed = is_allowed
        self.text = []
        self.links = []
        self.applications = []
        self.anchor = None
        self.image = ""
        self.skip = []
        self.accordions = set()
        self.error = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        css = attrs.get("style") or ""
        style = css.lower().replace(" ", "")
        if tag == "button" and not self.skip and attrs.get("aria-controls"):
            self.accordions.add(attrs["aria-controls"])
        # Question-and-answer panels are visible to readers after expanding a button.
        panel = tag == "div" and attrs.get("id") in self.accordions
        if (
            self.skip or tag in {"head", "title", "script", "style", "noscript", "template", "svg"}
            or ("hidden" in attrs and not panel) or attrs.get("aria-hidden") == "true"
            or "display:none" in style or "visibility:hidden" in style
        ):
            if tag not in self.VOID:
                self.skip.append(tag)
            return
        if self.base.host == "t.me":
            if "tgme_widget_message_photo_wrap" in (attrs.get("class") or "").split():
                match = re.search(r"""background-image:\s*url\(['"]?([^)'"]+)""", css)
                if match:
                    self.image = match[1]
        elif tag == "img" and not self.image and attrs.get("src"):
            name = (attrs.get("alt") or "") + " " + attrs["src"]
            if POSTER.search(name) and not re.search(r"logo|avatar|icon", name, re.I):
                self.image = attrs["src"]
        if tag == "a" and attrs.get("href"):
            try:
                link = self.base.join(attrs["href"].strip())
            except (ValueError, httpx.InvalidURL):
                return
            url = str(link.copy_with(fragment=None))
            if PDF_LINK.search(url):
                if len(self.links) < 24 and url not in self.links and self.is_allowed(url):
                    self.links.append(url)
            elif len(self.applications) < 100 and self.is_allowed(str(link)):
                self.anchor = (len(self.text), str(link), attrs.get("aria-label") or attrs.get("title"))

    def handle_endtag(self, tag):
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()
        elif not self.skip and tag == "a" and self.anchor:
            start, url, title = self.anchor
            label = " ".join(" ".join(self.text[start:]).split()) or title
            if label:
                self.applications.append((label[:180], url))
            self.anchor = None

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)
        elif self.skip[-1] == "title" and ERROR_PAGE.match(data.strip()):
            self.error = True


async def _download(client: httpx.AsyncClient, url: str, is_allowed, limit: int):
    start = target = httpx.URL(url).copy_with(fragment=None)
    call = re.fullmatch(HUNGARY_CALL, str(start))
    for hop in range(MAX_REDIRECTS + 1):
        # Only the two official calls can issue a single temporary file URL.
        if target.host == "svcs-egress.dreamapply.com":
            if not call or hop != 1 or target.scheme != "https" or target.userinfo or target.port is not None:
                return None
        elif (call and hop) or not is_allowed(str(target)):
            return None
        async with client.stream("GET", target, follow_redirects=False) as response:
            if response.has_redirect_location:
                target = target.join(response.headers["location"]).copy_with(fragment=None)
                continue
            length = int(response.headers.get("content-length", 0))
            if response.status_code != 200 or length > limit:
                return None
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    return None
                data.extend(chunk)
            if call:
                if not data.startswith(b"%PDF-"):
                    return None
                target = start  # Cite the stable call, never the temporary URL.
            return target, response, bytes(data)
    return None


async def _poster(client, page: _Page) -> bytes:
    """Only the publisher or an approved Telegram embed may supply the poster."""
    def allowed(url: str) -> bool:
        target = httpx.URL(url)
        if target.scheme != "https" or target.userinfo or target.port:
            return False
        if page.base.host == "t.me":
            return bool(re.fullmatch(r"cdn\d+\.telesco\.pe", target.host))
        return target.host == page.base.host and page.is_allowed(url)

    try:
        image = str(page.base.join(page.image))
        result = await _download(client, image, allowed, MAX_IMAGE_BYTES)
        return result[2] if result else b""
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return b""  # Don't discard the original HTML when an illustration is unavailable.


def _prepare_image(data: bytes) -> bytes:
    """Bound image size and enlarge small text before vision recognition."""
    if len(data) > MAX_IMAGE_BYTES or not data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        return b""
    try:
        with pymupdf.open(stream=data, filetype="png" if data.startswith(b"\x89PNG") else "jpeg") as doc:
            page = doc[0]
            info = page.get_image_info()[0]
            width, height = info["width"], info["height"]
            if min(width, height) < 200 or width * height > MAX_PIXELS:
                return b""
            if 1400 <= max(width, height) <= 1800:
                return data
            zoom = 1800 / max(1, page.rect.width, page.rect.height)
            return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=90)
    except (RuntimeError, ValueError, IndexError, pymupdf.mupdf.FzErrorBase):
        return b""


async def _read(client, url, is_allowed, ocr) -> Document | None:
    result = await _download(client, url, is_allowed, MAX_BYTES)
    if not result:
        return None
    target, response, data = result
    loop = asyncio.get_running_loop()
    image = None
    if data.startswith(b"%PDF-"):
        scans = []
        pages = await loop.run_in_executor(PDF_WORKER, read_pdf, data, scans)
        if not pages:
            return None
        doc = Document(str(target), pages, True)
        if scans:
            await _scan_pdf(doc, data, scans, ocr)
        return doc
    elif data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        doc = Document(str(target), [""], False)
        image = data
    else:
        mime = response.headers.get("content-type", "").split(";")[0].lower()
        if mime not in {"", "text/html", "application/xhtml+xml", "text/plain"} or b"\0" in data:
            return None
        page = _Page(target, is_allowed)
        try:
            page.feed(data.decode(response.encoding or "utf-8", errors="replace"))
            page.close()
        except AssertionError:  # Invalid markup declarations in HTMLParser.
            return None
        text = " ".join(" ".join(page.text).split())
        if page.error or len(text) > MAX_CHARS or ERROR_PAGE.match(text):
            return None
        doc = Document(str(target), [text], False, page.links, page.applications)
        if ocr and page.image and (target.host == "t.me" or len(text) < 1800):
            image = await _poster(client, page)
    if image is not None:
        prepared = await loop.run_in_executor(PDF_WORKER, _prepare_image, image)
        await _recognize(doc, 1, prepared, ocr)
    return doc if any(doc.pages) else None


async def read_document(
    client: httpx.AsyncClient, url: str, is_allowed: Callable[[str], bool], *, fallback=None, ocr=None
) -> Document | None:
    """Use the supplied allow-list for the original URL, each redirect and every PDF link."""
    try:
        async with asyncio.timeout(15 + OCR_SECONDS if ocr else 15):
            return await _read(client, url, is_allowed, ocr)
    except (httpx.ConnectTimeout, httpx.ConnectError):
        # Only connectivity failures qualify, never a 404 or a rejected redirect.
        if fallback and is_allowed(url) and not PDF_LINK.search(url.split("#", 1)[0]):
            return await fallback(url)
        return None
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, LookupError):
        return None
