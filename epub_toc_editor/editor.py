"""EPUB container, OPF, Nav and NCX handling."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import posixpath
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit
import zipfile
import xml.etree.ElementTree as ET

from .parser import count_page_markers, document_title, extract_headings, extract_page_markers

CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
PACKAGE_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
EPUB_NS = "http://www.idpf.org/2007/ops"
XHTML_NS = "http://www.w3.org/1999/xhtml"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
XML_NS = "http://www.w3.org/XML/1998/namespace"
NS = {"opf": PACKAGE_NS, "dc": DC_NS, "epub": EPUB_NS, "xhtml": XHTML_NS}

for prefix, uri in (("dc", DC_NS), ("epub", EPUB_NS), ("xhtml", XHTML_NS), ("ncx", NCX_NS)):
    ET.register_namespace(prefix, uri)


@dataclass
class TocEntry:
    title: str
    href: str
    level: int
    depth: int = 0
    children: list["TocEntry"] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "href": self.href,
            "level": self.level,
            "depth": self.depth,
            "children": [child.to_dict() for child in self.children],
        }


@dataclass
class TocResult:
    output: str | None
    heading_count: int
    entries: list[TocEntry]
    page_marker_count: int = 0
    page_entries: int = 0

    @property
    def entry_count(self) -> int:
        return sum(1 for _ in self.walk())

    @property
    def page_numbers_available(self) -> bool:
        return self.page_entries > 0

    def walk(self):
        def visit(items):
            for item in items:
                yield item
                yield from visit(item.children)
        return visit(self.entries)

    def to_dict(self) -> dict[str, Any]:
        return {
            "output": self.output,
            "heading_count": self.heading_count,
            "entry_count": self.entry_count,
            "page_marker_count": self.page_marker_count,
            "page_entries": self.page_entries,
            "page_numbers_available": self.page_numbers_available,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _normal_path(path: str) -> str:
    return posixpath.normpath(path).lstrip("/")


def _resolve(base: str, href: str) -> str:
    return _normal_path(posixpath.join(posixpath.dirname(base), unquote(urlsplit(href).path)))


def _href(base: str, target: str) -> str:
    relative = posixpath.relpath(target, posixpath.dirname(base) or ".")
    return quote(relative, safe="/%:@-._~")


def _read_text(data: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _xml(data: bytes, name: str) -> ET.Element:
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"无法解析 EPUB 的 {name} XML：{exc}") from exc


def _manifest(package: ET.Element) -> dict[str, dict[str, str]]:
    result = {}
    for item in package.findall("opf:manifest/opf:item", NS):
        result[item.get("id", "")] = {
            "href": item.get("href", ""),
            "media_type": item.get("media-type", ""),
            "properties": item.get("properties", ""),
        }
    return result


def _text_content(root: ET.Element, path: str, default: str = "") -> str:
    node = root.find(path, NS)
    return ("".join(node.itertext()).strip() if node is not None else default)


def _build_tree(flat: list[tuple[str, str, int]]) -> list[TocEntry]:
    roots: list[TocEntry] = []
    stack: list[TocEntry] = []
    for title, href, level in flat:
        entry = TocEntry(title, href, level)
        while stack and stack[-1].level >= level:
            stack.pop()
        entry.depth = len(stack)
        if stack:
            stack[-1].children.append(entry)
        else:
            roots.append(entry)
        stack.append(entry)
    return roots


def _nav_xml(entries: list[TocEntry], language: str, book_title: str, page_entries: list[tuple[str, str]]) -> bytes:
    ET.register_namespace("", XHTML_NS)
    html = ET.Element(f"{{{XHTML_NS}}}html")
    head = ET.SubElement(html, f"{{{XHTML_NS}}}head")
    ET.SubElement(head, f"{{{XHTML_NS}}}title").text = book_title or "Table of Contents"
    body = ET.SubElement(html, f"{{{XHTML_NS}}}body")
    nav = ET.SubElement(body, f"{{{XHTML_NS}}}nav", {f"{{{EPUB_NS}}}type": "toc", "id": "toc"})
    ET.SubElement(nav, f"{{{XHTML_NS}}}h1").text = "目录"

    def add(parent: ET.Element, items: list[TocEntry]) -> None:
        ol = ET.SubElement(parent, f"{{{XHTML_NS}}}ol")
        for item in items:
            li = ET.SubElement(ol, f"{{{XHTML_NS}}}li")
            ET.SubElement(li, f"{{{XHTML_NS}}}a", {"href": item.href}).text = item.title
            if item.children:
                add(li, item.children)

    add(nav, entries)
    if page_entries:
        page_nav = ET.SubElement(body, f"{{{XHTML_NS}}}nav", {f"{{{EPUB_NS}}}type": "page-list", "id": "page-list"})
        ET.SubElement(page_nav, f"{{{XHTML_NS}}}h2").text = "页码"
        page_ol = ET.SubElement(page_nav, f"{{{XHTML_NS}}}ol")
        for label, href in page_entries:
            li = ET.SubElement(page_ol, f"{{{XHTML_NS}}}li")
            ET.SubElement(li, f"{{{XHTML_NS}}}a", {"href": href}).text = label
    html.set("lang", language or "und")
    html.set(f"{{{XML_NS}}}lang", language or "und")
    return ET.tostring(html, encoding="utf-8", xml_declaration=True)


def _ncx_xml(entries: list[TocEntry], book_title: str, uid: str, page_entries: list[tuple[str, str]]) -> bytes:
    ET.register_namespace("", NCX_NS)
    ncx = ET.Element(f"{{{NCX_NS}}}ncx", {"version": "2005-1"})
    head = ET.SubElement(ncx, f"{{{NCX_NS}}}head")
    ET.SubElement(head, f"{{{NCX_NS}}}meta", {"name": "dtb:uid", "content": uid})
    ET.SubElement(head, f"{{{NCX_NS}}}meta", {"name": "dtb:depth", "content": str(_tree_depth(entries))})
    numeric_pages = [int(label) for label, _ in page_entries if label.isdigit()]
    ET.SubElement(head, f"{{{NCX_NS}}}meta", {"name": "dtb:totalPageCount", "content": str(len(page_entries))})
    ET.SubElement(head, f"{{{NCX_NS}}}meta", {"name": "dtb:maxPageNumber", "content": str(max(numeric_pages, default=0))})
    doc_title = ET.SubElement(ncx, f"{{{NCX_NS}}}docTitle")
    ET.SubElement(doc_title, f"{{{NCX_NS}}}text").text = book_title or "Table of Contents"
    nav_map = ET.SubElement(ncx, f"{{{NCX_NS}}}navMap")
    counter = 0

    def add(parent: ET.Element, items: list[TocEntry]) -> None:
        nonlocal counter
        for item in items:
            counter += 1
            point = ET.SubElement(parent, f"{{{NCX_NS}}}navPoint", {"id": f"navPoint-{counter}", "playOrder": str(counter)})
            label = ET.SubElement(point, f"{{{NCX_NS}}}navLabel")
            ET.SubElement(label, f"{{{NCX_NS}}}text").text = item.title
            ET.SubElement(point, f"{{{NCX_NS}}}content", {"src": item.href})
            if item.children:
                add(point, item.children)

    add(nav_map, entries)
    if page_entries:
        page_list = ET.SubElement(ncx, f"{{{NCX_NS}}}pageList")
        page_counter = counter
        for index, (label, href) in enumerate(page_entries, start=1):
            page_counter += 1
            target = ET.SubElement(page_list, f"{{{NCX_NS}}}pageTarget", {"type": "normal", "id": f"pageTarget-{index}", "value": label, "playOrder": str(page_counter)})
            nav_label = ET.SubElement(target, f"{{{NCX_NS}}}navLabel")
            ET.SubElement(nav_label, f"{{{NCX_NS}}}text").text = label
            ET.SubElement(target, f"{{{NCX_NS}}}content", {"src": href})
    return ET.tostring(ncx, encoding="utf-8", xml_declaration=True)


def _opf_xml(package: ET.Element) -> bytes:
    ET.register_namespace("", PACKAGE_NS)
    return ET.tostring(package, encoding="utf-8", xml_declaration=True)


def _tree_depth(entries: list[TocEntry]) -> int:
    return max((item.depth + 1 for item in _walk(entries)), default=0)


def _walk(entries: list[TocEntry]):
    for item in entries:
        yield item
        yield from _walk(item.children)


def update_epub(
    input_path: str | Path,
    output_path: str | Path | None = None,
    *,
    max_level: int = 6,
    dry_run: bool = False,
) -> TocResult:
    """Generate a detailed TOC from all linear EPUB content documents.

    Existing files are copied byte-for-byte except for content XHTML files
    where missing/duplicate heading IDs are fixed, the OPF, and Nav/NCX.
    """
    input_path = Path(input_path)
    with zipfile.ZipFile(input_path, "r") as source_zip:
        names = source_zip.namelist()
        if "META-INF/container.xml" not in names:
            raise ValueError("这不是有效 EPUB：缺少 META-INF/container.xml")
        container = _xml(source_zip.read("META-INF/container.xml"), "container.xml")
        rootfile = container.find(f".//{{{CONTAINER_NS}}}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("container.xml 中没有找到 OPF 文件")
        opf_path = _normal_path(rootfile.get("full-path", ""))
        package = _xml(source_zip.read(opf_path), opf_path)
        manifest = _manifest(package)
        spine = package.find("opf:spine", NS)
        if spine is None:
            raise ValueError("OPF 缺少 spine")
        linear_paths: list[tuple[str, str]] = []
        for ref in spine.findall("opf:itemref", NS):
            if ref.get("linear", "yes").lower() == "no":
                continue
            item = manifest.get(ref.get("idref", ""))
            if not item or item["media_type"] not in {"application/xhtml+xml", "text/html"}:
                continue
            path = _resolve(opf_path, item["href"])
            if path in names:
                linear_paths.append((path, item["properties"]))

        flat: list[tuple[str, str, int]] = []
        updated_files: dict[str, bytes] = {}
        heading_count = 0
        page_marker_count = 0
        page_entries: list[tuple[str, str]] = []
        for path, properties in linear_paths:
            if "nav" in properties.split():
                continue
            text = _read_text(source_zip.read(path))
            page_marker_count += count_page_markers(text)
            for marker in extract_page_markers(text):
                page_entries.append((marker.label, _href(opf_path, path) + "#" + quote(marker.anchor, safe="-._~%")))
            headings, updated = extract_headings(text, max_level=max_level)
            if headings:
                for heading in headings:
                    flat.append((heading.title, _href(opf_path, path) + "#" + quote(heading.anchor, safe="-._~%"), heading.level))
                heading_count += len(headings)
                if updated != text:
                    updated_files[path] = updated.encode("utf-8")
            else:
                title = document_title(text) or Path(path).stem.replace("_", " ")
                flat.append((title, _href(opf_path, path), 1))
        entries = _build_tree(flat)

        language = _text_content(package, "opf:metadata/dc:language", "und")
        book_title = _text_content(package, "opf:metadata/dc:title", input_path.stem)
        uid_node = package.find("opf:metadata/dc:identifier", NS)
        uid = (uid_node.text or "book") if uid_node is not None else "book"

        _nav_id, nav_path = _ensure_manifest_item(package, manifest, opf_path, "nav", "nav.xhtml", "application/xhtml+xml", "nav")
        nav_data = _nav_xml(entries, language, book_title, page_entries)
        ncx_id, ncx_path = _ensure_ncx(package, manifest, opf_path)
        _set_spine_toc(spine, ncx_id)
        ncx_data = _ncx_xml(entries, book_title, uid, page_entries)
        opf_data = _opf_xml(package)

        output = None if dry_run else str(Path(output_path or input_path.with_name(input_path.stem + ".toc.epub")))
        if output:
            output_path_obj = Path(output)
            output_path_obj.parent.mkdir(parents=True, exist_ok=True)
            replacements = {**updated_files, opf_path: opf_data, nav_path: nav_data, ncx_path: ncx_data}
            # Opening the destination before closing the input archive would
            # truncate an in-place update. Write a sibling temporary archive
            # in that case, then atomically replace the original.
            same_file = output_path_obj.resolve() == input_path.resolve()
            actual_output = output_path_obj.with_name(output_path_obj.name + ".tmp") if same_file else output_path_obj
            with zipfile.ZipFile(actual_output, "w") as target_zip:
                for name in names:
                    if name in replacements:
                        continue
                    info = source_zip.getinfo(name)
                    target_zip.writestr(info, source_zip.read(name))
                for name, data in replacements.items():
                    target_zip.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
            if same_file:
                os.replace(actual_output, output_path_obj)
    return TocResult(output, heading_count, entries, page_marker_count, len(page_entries))


def _ensure_manifest_item(package: ET.Element, manifest: dict[str, dict[str, str]], opf_path: str, item_id: str, filename: str, media_type: str, properties: str) -> tuple[str, str]:
    for candidate_id, item in manifest.items():
        if properties in item["properties"].split():
            path = _resolve(opf_path, item["href"])
            return candidate_id, path
    existing_ids = set(manifest)
    item_id = item_id if item_id not in existing_ids else _unique_id(item_id, existing_ids)
    href = posixpath.join(posixpath.dirname(opf_path), filename)
    ET.SubElement(package.find("opf:manifest", NS), f"{{{PACKAGE_NS}}}item", {"id": item_id, "href": filename, "media-type": media_type, "properties": properties})
    return item_id, _normal_path(href)


def _ensure_ncx(package: ET.Element, manifest: dict[str, dict[str, str]], opf_path: str) -> tuple[str, str]:
    spine = package.find("opf:spine", NS)
    existing_id = spine.get("toc") if spine is not None else None
    if existing_id and existing_id in manifest:
        return existing_id, _resolve(opf_path, manifest[existing_id]["href"])
    for item_id, item in manifest.items():
        if item["media_type"] == "application/x-dtbncx+xml":
            return item_id, _resolve(opf_path, item["href"])
    existing_ids = set(manifest)
    item_id = _unique_id("ncx", existing_ids)
    href = "toc.ncx"
    ET.SubElement(package.find("opf:manifest", NS), f"{{{PACKAGE_NS}}}item", {"id": item_id, "href": href, "media-type": "application/x-dtbncx+xml"})
    return item_id, _normal_path(posixpath.join(posixpath.dirname(opf_path), href))


def _set_spine_toc(spine: ET.Element, ncx_id: str) -> None:
    spine.set("toc", ncx_id)


def _unique_id(base: str, existing: set[str]) -> str:
    candidate, index = base, 2
    while candidate in existing:
        candidate = f"{base}-{index}"
        index += 1
    return candidate
