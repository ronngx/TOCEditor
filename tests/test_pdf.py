"""Check PDF contents, destinations, and printed TOC page numbers together."""

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
import zipfile

from PIL import Image
import pymupdf

from epub_toc_editor.pdf import export_epub_to_pdf
from tests.test_editor import make_epub


def make_pdf_fixture(path: Path) -> None:
    make_epub(path)
    with zipfile.ZipFile(path) as archive:
        files = {info.filename: archive.read(info) for info in archive.infolist()}
    files["OEBPS/chapter.xhtml"] = (
        '<html><head><title>Test book</title></head><body>'
        '<h1>First chapter</h1><div>Direct div text is preserved.</div>'
        '<p>中文内容与英文 Mixed text.</p><p><img src="art.png"/></p>'
        + '<p>This is enough text to exercise pagination. ' + 'Long body text. ' * 180 + '</p>'
        + ('<p>' + 'More body text across several pages. ' * 100 + '</p>') * 8
        + '<h3>Later section &amp; details</h3><p>Later section body.</p>'
        '<h4>Nested topic</h4><p>This topic must stay in the PDF.</p>'
        '<h3>Repeated title</h3><p>First instance.</p>'
        '<h3>Repeated title</h3><p>Second instance.</p>'
        '<div hidden="hidden"><h2>Hidden heading</h2></div>'
        '</body></html>'
    ).encode()
    image = BytesIO()
    Image.new("RGB", (1200, 40), "blue").save(image, format="PNG")
    files["OEBPS/art.png"] = image.getvalue()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


class PdfTests(unittest.TestCase):
    def test_final_page_numbers_links_and_content(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "book.epub", Path(directory) / "book.pdf"
            make_pdf_fixture(source)
            count = export_epub_to_pdf(source, target)
            with pymupdf.open(target) as pdf:
                self.assertEqual(count, len(pdf))
                outline = pdf.get_toc()
                self.assertEqual([item[0] for item in outline], [1, 2, 3, 2, 2])
                self.assertGreater(outline[1][2], outline[0][2])
                for _, title, page_number in outline:
                    self.assertIn(title, pdf[page_number - 1].get_text())
                text = "".join(page.get_text() for page in pdf)
                self.assertIn("Direct div text is preserved.", text)
                self.assertIn("中文内容", text)
                self.assertNotIn("Hidden heading", text)
                self.assertTrue(any(page.get_images() for page in pdf))
                # Every printed TOC number must equal the destination's
                # actual one-based PDF page index, including the TOC pages.
                numbers_checked = 0
                for page in pdf:
                    textpage = page.get_textpage()
                    for link in page.get_links():
                        self.assertTrue(0 <= link["page"] < len(pdf))
                        label = page.get_textbox(link["from"], textpage=textpage).strip()
                        if label.isdigit():
                            self.assertEqual(int(label), link["page"] + 1)
                            numbers_checked += 1
                self.assertEqual(numbers_checked, len(outline))
                # Repeated titles on one page must still have distinct
                # destinations at their own vertical heading positions.
                repeated = pdf.get_toc(simple=False)[-2:]
                self.assertNotEqual(repeated[0][3]["to"], repeated[1][3]["to"])

    def test_depth_limit_keeps_lower_headings_in_body(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "book.epub", Path(directory) / "book.pdf"
            make_pdf_fixture(source)
            export_epub_to_pdf(source, target, max_level=3)
            with pymupdf.open(target) as pdf:
                self.assertNotIn("Nested topic", [entry[1] for entry in pdf.get_toc()])
                self.assertIn("Nested topic", "".join(page.get_text() for page in pdf))

    def test_source_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.epub"
            make_epub(source)
            original = source.read_bytes()
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                export_epub_to_pdf(source, source)
            self.assertEqual(original, source.read_bytes())
