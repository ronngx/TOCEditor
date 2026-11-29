"""Create a fixed-layout PDF and a page-numbered table of contents from EPUB."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
from io import BytesIO
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import urlsplit
import zipfile

from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)
from reportlab.platypus.tableofcontents import TableOfContents

from .editor import CONTAINER_NS, NS, _manifest, _normal_path, _read_text, _resolve, _xml
from .parser import document_title


@dataclass
class PdfBlock:
    kind: str
    text: str
    level: int = 0


class _BodyParser(HTMLParser):
    """Extract readable paragraphs/headings while ignoring document metadata."""

    BLOCK_TAGS = {"p", "li", "blockquote", "pre", "div", "section", "article", "tr"}
    HEADING_TAGS = {f"h{i}": i for i in range(1, 7)}
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr", "image"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[PdfBlock] = []
        self.current: list[str] = []
        self.current_kind: str | None = None
        self.current_level = 0
        self.stack: list[tuple[str, bool]] = []
        self.title = ""

    @property
    def hidden(self) -> bool:
        return bool(self.stack and self.stack[-1][1])

    def _append(self, text: str) -> None:
        if not self.hidden:
            if text.strip():
                self.current_kind = self.current_kind or "paragraph"
            self.current.append(text)

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", unescape("".join(self.current))).strip()
        if text and self.current_kind:
            self.blocks.append(PdfBlock(self.current_kind, text, self.current_level))
        self.current = []
        self.current_kind = None
        self.current_level = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        values = dict(attrs)
        style = re.sub(r"\s+", "", values.get("style") or "").lower()
        hidden = self.hidden or tag in {"head", "script", "style", "title"} or "hidden" in values or values.get("aria-hidden") == "true" or "display:none" in style or "visibility:hidden" in style
        if tag in self.HEADING_TAGS and values.get("title") and not self.title:
            self.title = values["title"]
        if tag not in self.VOID_TAGS:
            self.stack.append((tag, hidden))
        if hidden:
            return
        if tag in self.HEADING_TAGS:
            self._flush()
            self.current_kind = "heading"
            self.current_level = self.HEADING_TAGS[tag]
        elif tag in self.BLOCK_TAGS:
            self._flush()
            self.current_kind = "paragraph"
        elif tag == "br":
            self._append(" ")
        elif tag in {"td", "th"}:
            self._append(" | ")
        elif tag in {"img", "image"}:
            self._flush()
            src = values.get("src") or values.get("href") or values.get("xlink:href")
            if src:
                self.blocks.append(PdfBlock("image", src))
            elif values.get("alt"):
                self.blocks.append(PdfBlock("paragraph", values["alt"]))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self.hidden and (tag in self.HEADING_TAGS or tag in self.BLOCK_TAGS):
            self._flush()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        self._append(data)

    def handle_entityref(self, name: str) -> None:
        self._append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._append(f"&#{name};")


def _blocks(source: str) -> tuple[list[PdfBlock], str]:
    parser = _BodyParser()
    parser.feed(source)
    parser.close()
    parser._flush()
    return parser.blocks, parser.title


class _PdfDocument(BaseDocTemplate):
    def __init__(self, filename: str | Path, styles: dict[str, ParagraphStyle], font_name: str, title: str) -> None:
        super().__init__(
            str(filename),
            pagesize=A4,
            leftMargin=22 * mm,
            rightMargin=18 * mm,
            topMargin=20 * mm,
            bottomMargin=20 * mm,
            title=title,
        )
        self.styles_for_pdf = styles
        self.font_name = font_name
        self._heading_stack: list[int] = []
        self._heading_count = 0
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="normal")
        self.addPageTemplates([PageTemplate(id="main", frames=[frame], onPage=self._draw_page_number)])

    def _draw_page_number(self, canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(self.font_name, 9)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, str(doc.page))
        canvas.restoreState()

    def beforeDocument(self) -> None:
        super().beforeDocument()
        self._heading_stack = []
        self._heading_count = 0

    def afterFlowable(self, flowable) -> None:
        if not isinstance(flowable, Paragraph):
            return
        style_name = flowable.style.name
        if not style_name.startswith("Heading"):
            return
        level = int(style_name.removeprefix("Heading"))
        text = flowable.getPlainText()
        self._heading_count += 1
        key = f"heading-{self._heading_count}"
        top = self.frame._y + flowable.height + flowable.getSpaceAfter()
        self.canv.bookmarkHorizontalAbsolute(key, top)
        while self._heading_stack and self._heading_stack[-1] >= level:
            self._heading_stack.pop()
        outline_level = len(self._heading_stack)
        self.canv.addOutlineEntry(text, key, level=outline_level, closed=False)
        self._heading_stack.append(level)
        self.notify("TOCEntry", (outline_level, _escape_paragraph(text), self.page, key))


def _styles(font_name: str) -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    result: dict[str, ParagraphStyle] = {
        "Title": ParagraphStyle("Title", parent=base["Title"], fontName=font_name, fontSize=22, leading=30, alignment=TA_CENTER, spaceAfter=20 * mm, wordWrap="CJK"),
        "TOCHeading": ParagraphStyle("TOCHeading", parent=base["Heading1"], fontName=font_name, fontSize=18, leading=24, alignment=TA_CENTER, spaceAfter=10 * mm),
        "Body": ParagraphStyle("Body", parent=base["BodyText"], fontName=font_name, fontSize=10.5, leading=18, alignment=TA_JUSTIFY, firstLineIndent=2 * 10.5, spaceAfter=5, wordWrap="CJK"),
    }
    for level in range(1, 7):
        size = max(10, 18 - (level - 1) * 1.5)
        result[f"Heading{level}"] = ParagraphStyle(
            f"Heading{level}", parent=base[f"Heading{min(level, 3)}"], fontName=font_name,
            fontSize=size, leading=size * 1.45, alignment=TA_LEFT,
            spaceBefore=12 if level <= 2 else 8, spaceAfter=6,
            keepWithNext=True,
            wordWrap="CJK",
        )
    return result


def _register_font(font_path: str | Path | None) -> str:
    if font_path:
        path = Path(font_path)
        if not path.is_file():
            raise ValueError(f"找不到字体文件：{path}")
        pdfmetrics.registerFont(TTFont("EPUBFont", str(path)))
        pdfmetrics.registerFontFamily("EPUBFont", normal="EPUBFont", bold="EPUBFont", italic="EPUBFont", boldItalic="EPUBFont")
        return "EPUBFont"
    # STSong-Light is a standard PDF CJK font and works without bundling a
    # large font file. Readers that lack it can substitute a CJK font.
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdfmetrics.registerFontFamily("STSong-Light", normal="STSong-Light", bold="STSong-Light", italic="STSong-Light", boldItalic="STSong-Light")
    return "STSong-Light"


def _escape_paragraph(text: str) -> str:
    return escape(text, quote=False).replace("\n", "<br/>")


def _image_flowable(source_zip: zipfile.ZipFile, base: str, href: str) -> Image:
    if urlsplit(href).scheme or href.startswith("//"):
        raise ValueError(f"PDF 仅支持 EPUB 内部图片：{href}")
    path = _resolve(base, href)
    if path not in source_zip.namelist():
        raise ValueError(f"PDF 正文图片不存在：{path}")
    try:
        image = Image(BytesIO(source_zip.read(path)))
        scale = min(1, (A4[0] - 40 * mm - 12) / image.imageWidth, (A4[1] - 55 * mm) / image.imageHeight)
        image.drawWidth = image.imageWidth * scale
        image.drawHeight = image.imageHeight * scale
        image.hAlign = "CENTER"
        image.spaceBefore = image.spaceAfter = 8
        return image
    except Exception as exc:
        raise ValueError(f"无法渲染图片 {path}：{exc}") from exc


def export_epub_to_pdf(input_path: str | Path, output_path: str | Path, *, font_path: str | Path | None = None, max_level: int = 6) -> int:
    """Render an EPUB into a fixed-layout PDF with a page-numbered TOC."""
    input_path = Path(input_path)
    output_path = Path(output_path)
    if input_path.resolve() == output_path.resolve() or (output_path.exists() and os.path.samefile(input_path, output_path)):
        raise ValueError("PDF 输出路径不能覆盖输入 EPUB")
    if not 1 <= max_level <= 6:
        raise ValueError("max_level 必须在 1 到 6 之间")
    font_name = _register_font(font_path)
    styles = _styles(font_name)

    with zipfile.ZipFile(input_path, "r") as source_zip:
        container = _xml(source_zip.read("META-INF/container.xml"), "container.xml")
        rootfile = container.find(f".//{{{CONTAINER_NS}}}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("这不是有效 EPUB：找不到 OPF 文件")
        opf_path = _normal_path(rootfile.get("full-path", ""))
        package = _xml(source_zip.read(opf_path), opf_path)
        manifest = _manifest(package)
        spine = package.find("opf:spine", NS)
        if spine is None:
            raise ValueError("OPF 缺少 spine")
        title_node = package.find("opf:metadata/dc:title", NS)
        book_title = "".join(title_node.itertext()).strip() if title_node is not None else input_path.stem
        documents: list[list[Any]] = []
        old_toc_paths = {
            _resolve(opf_path, ref.get("href", ""))
            for ref in package.findall("opf:guide/opf:reference", NS)
            if ref.get("type") == "toc"
        }
        for ref in spine.findall("opf:itemref", NS):
            if ref.get("linear", "yes").lower() == "no":
                continue
            item = manifest.get(ref.get("idref", ""))
            if not item or item["media_type"] not in {"application/xhtml+xml", "text/html"} or "nav" in item["properties"].split():
                continue
            path = _resolve(opf_path, item["href"])
            if path in old_toc_paths:
                continue
            source = _read_text(source_zip.read(path))
            # Sigil's generated HTML TOC is redundant with the new PDF TOC.
            if re.search(r'class=[\"\'][^\"\']*\bsgc-toc-title\b', source):
                continue
            blocks, heading_title = _blocks(source)
            if not blocks:
                continue
            rendered: list[Any] = []
            if not any(block.kind == "heading" and block.level <= max_level for block in blocks):
                title = document_title(source) or heading_title or Path(path).stem.replace("_", " ")
                rendered.append(Paragraph(_escape_paragraph(title), styles["Heading1"]))
            for block in blocks:
                if block.kind == "heading":
                    style = styles[f"Heading{block.level}"] if block.level <= max_level else styles["Body"]
                    rendered.append(Paragraph(_escape_paragraph(block.text), style))
                elif block.kind == "paragraph":
                    rendered.append(Paragraph(_escape_paragraph(block.text), styles["Body"]))
                elif block.kind == "image":
                    rendered.append(_image_flowable(source_zip, path, block.text))
            documents.append(rendered)

    if not documents:
        raise ValueError("EPUB 中没有可导出的正文")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    toc = TableOfContents()
    toc.levelStyles = [
        ParagraphStyle(f"TOCLevel{i}", fontName=font_name, fontSize=max(9, 11 - i * 0.5), leftIndent=i * 6 * mm, firstLineIndent=0, leading=15, wordWrap="CJK", spaceBefore=4)
        for i in range(6)
    ]
    story: list[Any] = [Spacer(1, 25 * mm), Paragraph(_escape_paragraph(book_title), styles["Title"]), Paragraph("自动生成目录", styles["Body"]), PageBreak(), Paragraph("目录", styles["TOCHeading"]), toc, PageBreak()]
    for index, rendered in enumerate(documents):
        if index:
            story.append(PageBreak())
        story.extend(rendered)
    # Pagination includes the TOC itself. multiBuild repeats layout until its
    # recorded page numbers converge, then publish only the complete PDF.
    handle, temp_path = tempfile.mkstemp(prefix=".toceditor-", suffix=".pdf", dir=output_path.parent)
    os.close(handle)
    try:
        doc = _PdfDocument(temp_path, styles, font_name, book_title)
        doc.multiBuild(story)
        os.replace(temp_path, output_path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return doc.page
