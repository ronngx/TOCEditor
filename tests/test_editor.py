import tempfile
import unittest
from pathlib import Path
import zipfile

from epub_toc_editor.editor import update_epub
from epub_toc_editor.parser import count_page_markers, extract_page_markers


def make_epub(path: Path, with_pages: bool = False) -> None:
    files = {
        "mimetype": b"application/epub+zip",
        "META-INF/container.xml": b'''<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>''',
        "OEBPS/content.opf": '''<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>测试书</dc:title><dc:language>zh-CN</dc:language><dc:identifier>urn:test</dc:identifier></metadata><manifest><item id="ch1" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="ch1"/></spine></package>'''.encode(),
        "OEBPS/chapter.xhtml": ('''<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body><span epub:type="pagebreak" id="page-1" title="1"/><h1>第一章 总论</h1><h2>1.1 <em>背景</em></h2><h3>研究范围</h3><h2>1.2 背景</h2><h2>1.3 背景</h2></body></html>''' if with_pages else '''<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body><h1>第一章 总论</h1><h2>1.1 <em>背景</em></h2><h3>研究范围</h3><h2>1.2 背景</h2><h2>1.3 背景</h2></body></html>''').encode(),
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data, compress_type=zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)


class EditorTests(unittest.TestCase):
    def test_page_marker_detection_is_explicit(self):
        source = '<span epub:type="pagebreak" id="p1" title="1"/><span role="doc-pagebreak" id="p2">2</span><span class="page-number">3</span>'
        self.assertEqual(count_page_markers(source), 2)
        self.assertEqual([(item.label, item.anchor) for item in extract_page_markers(source)], [("1", "p1"), ("2", "p2")])

    def test_generates_nav_ncx_and_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.epub"
            target = Path(directory) / "out.epub"
            make_epub(source)
            result = update_epub(source, target)
            self.assertEqual(result.heading_count, 5)
            self.assertEqual(result.entry_count, 5)
            self.assertFalse(result.page_numbers_available)
            with zipfile.ZipFile(target) as z:
                self.assertIn("OEBPS/nav.xhtml", z.namelist())
                self.assertIn("OEBPS/toc.ncx", z.namelist())
                content = z.read("OEBPS/chapter.xhtml").decode()
                ncx = z.read("OEBPS/toc.ncx").decode()
                self.assertIn('id="第一章-总论"', content)
                self.assertIn('id="section-1-1-背景"', content)
                self.assertIn('id="section-1-2-背景"', content)
                self.assertIn("<navPoint id=\"navPoint-2\"", ncx)
                self.assertLess(ncx.index("navPoint-2"), ncx.index("</navPoint>", ncx.index("navPoint-2")))

    def test_publisher_page_markers_generate_page_lists(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.epub"
            target = Path(directory) / "out.epub"
            make_epub(source, with_pages=True)
            result = update_epub(source, target)
            self.assertTrue(result.page_numbers_available)
            with zipfile.ZipFile(target) as z:
                self.assertIn('epub:type="page-list"', z.read("OEBPS/nav.xhtml").decode())
                self.assertIn("<pageList>", z.read("OEBPS/toc.ncx").decode())

    def test_page_without_headings_uses_document_title(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.epub"
            make_epub(source)
            # Replace the body with a page that has no outline elements.
            replacement = Path(directory) / "replacement.epub"
            with zipfile.ZipFile(source) as old, zipfile.ZipFile(replacement, "w") as new:
                for info in old.infolist():
                    if info.filename != "OEBPS/chapter.xhtml":
                        new.writestr(info, old.read(info.filename))
                new.writestr("OEBPS/chapter.xhtml", '<html><head><title>版权页</title></head><body><p>内容</p></body></html>'.encode())
            replacement.replace(source)
            result = update_epub(source, Path(directory) / "out.epub")
            self.assertEqual(result.heading_count, 0)
            self.assertEqual(result.entries[0].title, "版权页")


if __name__ == "__main__":
    unittest.main()
