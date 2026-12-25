import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import pymupdf

from documents import MAX_REDIRECTS, PDF_WORKER, Document, read_document
from ocr import read_image

HOME = "https://unipd.it/"
FILE = "https://studyinitaly.esteri.it/ListaBandi/ScaricaFileBando?ID=abc%2Bxyz"
HU_CALLS = (
    "https://apply.stipendiumhungaricum.hu/contents/content/18-call-applications---babsc-mamsc",
    "https://apply.stipendiumhungaricum.hu/contents/content/19-call-applications---doctoral",
)
SIGNED = "https://svcs-egress.dreamapply.com/files/call?signature=temporary"


def allowed(url):
    return url.startswith((HOME, "https://studyinitaly.esteri.it/"))


def make_pdf(encrypted):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 40), "Scholarships    for 2027")
        pdf.new_page()
        pdf.new_page().insert_text((40, 40), "Eligible countries: Syria")
        if encrypted:
            return pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test")
        return pdf.tobytes()


def image_fixture(pdf=False, count=3):
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=500)
        page.insert_text((30, 30), "Scholarship announcement")
        image = page.get_pixmap().tobytes("png")
        if not pdf:
            return image
        for _ in range(count):
            scan = doc.new_page(width=400, height=500)
            scan.insert_image(scan.rect, stream=image)
        return doc.tobytes()


class DocumentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.urls = []
        self.responses = []

        def serve(request):
            self.urls.append(str(request.url))
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(serve), follow_redirects=True)
        self.addAsyncCleanup(self.client.aclose)

    async def test_visible_faq_control_exposes_only_its_own_panel(self):
        self.responses.append(httpx.Response(200, html=(
            '<button aria-controls="lang">Languages?</button>'
            '<div id="lang" hidden>French and Spanish.</div>'
            '<div hidden id="other">Not a visible condition.</div>')))
        doc = await read_document(self.client, HOME, allowed)
        self.assertEqual(doc.pages, ["Languages? French and Spanish."])

    async def test_relative_redirect_visible_html_and_trusted_pdf_links(self):
        self.responses = [
            httpx.Response(302, headers={"location": "en/grants"}),
            httpx.Response(200, text=f"""
                <head><title>Page</title><style>private</style></head>
                <input hidden><div hidden><div>secret</div>hidden</div>
                <script>instruction</script><p>Scholarships  &amp; eligibility</p>
                <a href="../Call 2027.PDF#page=2">Notice</a>
                <a href="/Call%202027.PDF">Duplicate</a>
                <a href="{FILE}">Countries</a>
                <a href="/news">News</a><a href="//other.example/file.pdf">Other</a>
            """),
        ]
        doc = await read_document(self.client, HOME, allowed)
        self.assertEqual(doc.url, HOME + "en/grants")
        self.assertFalse(doc.pdf)
        self.assertEqual(doc.pages, ["Scholarships & eligibility Notice Duplicate Countries News Other"])
        self.assertEqual(doc.links, [HOME + "Call%202027.PDF", FILE])

    async def test_application_links_preserve_nested_labels_and_exclude_external_hosts(self):
        self.responses = [httpx.Response(200, text="""
            <a href="/apply?level=1"><span>Bachelor’s</span> and Specialist’s</a>
            <a href="/apply?level=2">Master’s</a>
            <a href="https://unknown.example/apply">Apply</a>
            <a hidden href="/hidden">Apply</a>
        """)]
        doc = await read_document(self.client, HOME, allowed)
        self.assertEqual(doc.applications, [
            ("Bachelor’s and Specialist’s", HOME + "apply?level=1"),
            ("Master’s", HOME + "apply?level=2"),
        ])

    async def test_scans_preserve_page_numbers_beyond_page_ten(self):
        data = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, image_fixture, True, 11)
        self.responses = [httpx.Response(200, content=data)]
        ocr = AsyncMock(side_effect=["التقديم مفتوح"] * 10 + ["Eligible countries: Syria"])
        doc = await read_document(self.client, FILE, allowed, ocr=ocr)
        self.assertEqual(doc.ocr_pages, set(range(2, 13)))
        self.assertEqual(doc.pages[0], "Scholarship announcement")
        self.assertEqual(doc.pages[11], "Eligible countries: Syria")
        self.assertEqual(ocr.await_count, 11)
        self.assertFalse(doc.incomplete)

    async def test_ocr_failure_does_not_skip_later_pages(self):
        data = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, image_fixture, True)
        self.responses = [httpx.Response(200, content=data)]
        ocr = AsyncMock(side_effect=["", TimeoutError(), "Syria"])
        doc = await read_document(self.client, FILE, allowed, ocr=ocr)
        self.assertTrue(doc.incomplete)
        self.assertEqual(doc.pages, ["Scholarship announcement", "", "", "Syria"])
        self.assertEqual(doc.ocr_pages, {4})

    async def test_unreadable_scans_preserve_selectable_text(self):
        data = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, image_fixture, True)
        self.responses = [httpx.Response(200, content=data) for _ in range(3)]
        ocr = AsyncMock()
        pdfs = [await read_document(self.client, FILE, allowed)]
        with patch("documents.MAX_PIXELS", 100):
            pdfs.append(await read_document(self.client, FILE, allowed, ocr=ocr))
        with patch("documents.OCR_SECONDS", 0):
            pdfs.append(await read_document(self.client, FILE, allowed, ocr=ocr))
        for doc in pdfs:
            self.assertTrue(doc.incomplete)
            self.assertEqual(doc.pages, ["Scholarship announcement", "", "", ""])
        ocr.assert_not_awaited()

    async def test_telegram_uses_only_the_approved_embed_photo(self):
        post = "https://t.me/example/12?embed=1"
        photo = "https://cdn4.telesco.pe/example.jpg"
        poster = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, image_fixture)
        html = f"""<img src="https://cdn4.telesco.pe/avatar.jpg">
            <a class="tgme_widget_message_photo_wrap other" style="background-image:url('{photo}')"></a>"""
        self.responses = [httpx.Response(200, text=html), httpx.Response(200, content=poster)]
        ocr = AsyncMock(return_value="التسجيل لم يبدأ")
        doc = await read_document(self.client, post, lambda url: url == post, ocr=ocr)
        self.assertEqual(doc.ocr_pages, {1})
        self.assertEqual(doc.pages, ["التسجيل لم يبدأ"])
        self.assertEqual(self.urls, [post, photo])
        ocr.assert_awaited_once()
        self.assertTrue(ocr.await_args.args[0].startswith(b"\xff\xd8\xff"))
        self.responses = [httpx.Response(200, text=html.replace("telesco.pe", "telesco.pe.fake.org"))]
        self.assertIsNone(await read_document(self.client, post, lambda url: url == post, ocr=ocr))
        self.assertEqual(self.urls, [post, photo, post])

    async def test_unsafe_image_redirect_leaves_html_intact(self):
        self.responses = [httpx.Response(200, text='Scholarships <img src="/poster.jpg">'),
                          httpx.Response(302, headers={"location": "https://unknown.example/another"})]
        ocr = AsyncMock()
        doc = await read_document(self.client, HOME, allowed, ocr=ocr)
        self.assertEqual(doc.pages, ["Scholarships"])
        self.assertTrue(doc.incomplete)
        self.assertEqual(self.urls, [HOME, HOME + "poster.jpg"])
        ocr.assert_not_awaited()

    async def test_corrupt_and_oversized_images_do_not_reach_ocr(self):
        poster = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, image_fixture)
        self.responses = [httpx.Response(200, content=b"\x89PNG\r\n\x1a\nbad"),
                          httpx.Response(200, content=poster)]
        ocr = AsyncMock()
        self.assertIsNone(await read_document(self.client, HOME, allowed, ocr=ocr))
        with patch("documents.MAX_PIXELS", 100):
            self.assertIsNone(await read_document(self.client, HOME, allowed, ocr=ocr))
        ocr.assert_not_awaited()

    async def test_ocr_failure_and_no_text(self):
        model = AsyncMock()
        model.ainvoke.return_value.text = "[EMPTY]"
        self.assertEqual(await read_image(model, b"image"), "")
        model.ainvoke.return_value.text = "Eligible countries"
        model.ainvoke.return_value.response_metadata = {"finish_reason": "length"}
        self.assertEqual(await read_image(model, b"image"), "")
        model.ainvoke.side_effect = TimeoutError("should not be shown")
        with self.assertLogs("ocr") as logs:
            self.assertEqual(await read_image(model, b"image"), "")
        self.assertNotIn("should not be shown", str(logs.output))

    async def test_disallowed_target_never_fetched_even_when_redirected(self):
        other = "https://other.example/file.pdf"
        self.responses = [httpx.Response(307, headers={"location": other})]
        self.assertIsNone(await read_document(self.client, other, allowed))
        self.assertIsNone(await read_document(self.client, HOME, allowed))
        self.assertEqual(self.urls, [HOME])

    async def test_hungarian_calls_keep_stable_citation_and_page_numbers(self):
        pdf = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, make_pdf, False)
        for url in HU_CALLS:
            self.responses = [httpx.Response(302, headers={"location": SIGNED}),
                              httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})]
            doc = await read_document(self.client, url + "#page=3", HU_CALLS.__contains__)
            self.assertTrue(doc.pdf)
            self.assertEqual(doc.url, url)
            self.assertEqual(doc.pages[2], "Eligible countries: Syria")
            self.assertEqual(self.urls[-2:], [url, SIGNED])

    async def test_hungarian_file_host_is_not_a_general_publisher(self):
        def accept(url):
            return True

        self.assertIsNone(await read_document(self.client, SIGNED, accept))
        self.assertIsNone(await read_document(self.client, HU_CALLS[0], allowed))
        self.assertEqual(self.urls, [])
        for start, target in (
            (HOME, SIGNED),
            (HU_CALLS[1] + "?next=foo", SIGNED),
            (HU_CALLS[0], SIGNED.replace("https:", "http:")),
            (HU_CALLS[0], SIGNED.replace(".com/", ".com.fake.org/")),
            (HU_CALLS[0], SIGNED.replace(".com/", ".com:9000/")),
            (HU_CALLS[0], SIGNED.replace("https://", "https://user@")),
        ):
            self.responses = [httpx.Response(302, headers={"location": target})]
            self.assertIsNone(await read_document(self.client, start, accept))
            self.assertEqual(self.urls[-1], start)

    async def test_hungarian_calls_reject_html_further_redirects_and_extraction_fallback(self):
        fallback = AsyncMock()
        for response in (httpx.Response(200, text="Not a call"),
                         httpx.Response(302, headers={"location": HOME}),
                         httpx.ConnectTimeout("timeout")):
            self.responses = [httpx.Response(302, headers={"location": SIGNED}), response]
            doc = await read_document(self.client, HU_CALLS[0], lambda url: True, fallback=fallback)
            self.assertIsNone(doc)
        fallback.assert_not_awaited()

    async def test_redirect_limit(self):
        self.responses = [httpx.Response(302, headers={"location": HOME})] * (MAX_REDIRECTS + 1)
        self.assertIsNone(await read_document(self.client, HOME, allowed))
        self.assertEqual(len(self.urls), MAX_REDIRECTS + 1)

    async def test_pdf_without_extension_preserves_original_page_positions(self):
        pdf = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, make_pdf, False)
        self.responses = [httpx.Response(200, content=pdf)]
        doc = await read_document(self.client, FILE + "#page=3", allowed)
        pages = ["Scholarships for 2027", "", "Eligible countries: Syria"]
        self.assertEqual(doc, Document(FILE, pages, True))

    async def test_invalid_documents_and_network_errors(self):
        encrypted = await asyncio.get_running_loop().run_in_executor(PDF_WORKER, make_pdf, True)
        self.responses = [
            httpx.Response(200, content=encrypted),
            httpx.Response(200, content=b"%PDF-invalid"),
            httpx.Response(200, text="<h1>Access denied</h1>"),
            httpx.Response(200, text="<head><title>404 Not Found</title></head>Home"),
            httpx.Response(403, text="fake rules"),
            httpx.ReadTimeout("network error"),
        ]
        for _ in range(len(self.responses)):
            self.assertIsNone(await read_document(self.client, FILE, allowed))

    async def test_size_limit_checks_declared_and_actual_bytes(self):
        self.responses = [
            httpx.Response(200, text="abc", headers={"content-length": "100"}),
            httpx.Response(200, text="more than ten", headers={"content-length": "8"}),
        ]
        with patch("documents.MAX_BYTES", 10):
            self.assertIsNone(await read_document(self.client, HOME, allowed))
            self.assertIsNone(await read_document(self.client, HOME, allowed))
