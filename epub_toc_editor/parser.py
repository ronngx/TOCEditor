"""Small, forgiving XHTML heading parser used by the EPUB editor.

EPUB content is usually XHTML, but real books often contain HTML that is not
strict XML.  ``HTMLParser`` lets us handle both without introducing a large
HTML dependency.  It also gives us source offsets so IDs can be added while
leaving the author's markup intact.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import re


@dataclass
class Heading:
    level: int
    title: str
    anchor: str


@dataclass
class PageMarker:
    """A publisher-supplied printed page marker with a usable anchor."""

    label: str
    anchor: str


@dataclass
class _HeadingContext:
    level: int
    title_parts: list[str]
    start: int
    start_tag: str
    attrs: list[tuple[str, str | None]]
    hidden: bool
    anchor: str | None


def _clean_title(value: str) -> str:
    value = re.sub(r"\s+", " ", unescape(value)).strip()
    return value


def _is_hidden(attrs: list[tuple[str, str | None]]) -> bool:
    values = {key.lower(): (value or "") for key, value in attrs}
    if values.get("aria-hidden", "").lower() == "true":
        return True
    style = re.sub(r"\s+", "", values.get("style", "").lower())
    return "display:none" in style or "visibility:hidden" in style


class _HeadingParser(HTMLParser):
    def __init__(self, source: str, max_level: int) -> None:
        super().__init__(convert_charrefs=False)
        self.source = source
        self.max_level = max_level
        self.headings: list[Heading] = []
        self.in_heading: list[_HeadingContext] = []
        self.replacements: list[tuple[int, int, str]] = []
        self._offsets = [0]
        for match in re.finditer("\\n", source):
            self._offsets.append(match.end())

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._offsets[min(line - 1, len(self._offsets) - 1)] + column

    def _text(self, text: str) -> None:
        if self.in_heading:
            self.in_heading[-1].title_parts.append(text)

    def handle_data(self, data: str) -> None:
        self._text(data)

    def handle_entityref(self, name: str) -> None:
        self._text(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._text(f"&#{name};")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in {"br", "p", "div", "li"}:
            self._text(" ")
        if len(tag_lower) == 2 and tag_lower[0] == "h" and tag_lower[1].isdigit():
            level = int(tag_lower[1])
            if level <= self.max_level:
                raw_tag = self.get_starttag_text() or "<" + tag + ">"
                existing = next((value for key, value in attrs if key.lower() == "id"), None)
                self.in_heading.append(_HeadingContext(
                    level, [], self._offset(), raw_tag, attrs, _is_hidden(attrs), existing,
                ))
                return
        # Keep text in a heading when nested markup occurs.
        if self.in_heading and tag_lower in {"br", "p", "div"}:
            self._text(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if not (len(tag_lower) == 2 and tag_lower[0] == "h" and tag_lower[1].isdigit()):
            return
        if not self.in_heading:
            return
        context = self.in_heading.pop()
        title = _clean_title("".join(context.title_parts))
        if not title or context.hidden:
            return
        used = {item.anchor for item in self.headings}
        anchor = context.anchor or _slug(title)
        if not anchor:
            anchor = "section"
        candidate = anchor
        suffix = 2
        while candidate in used:
            candidate = f"{anchor}-{suffix}"
            suffix += 1
        anchor = candidate
        start = context.start
        end = start + len(context.start_tag)
        replacement = _with_id(context.start_tag, anchor, context.anchor is not None)
        if replacement != context.start_tag:
            self.replacements.append((start, end, replacement))
        self.headings.append(Heading(context.level, title, anchor))


def _slug(title: str) -> str:
    # Retain Unicode letters (useful for Chinese/Japanese headings) and make
    # punctuation harmless in fragment identifiers.
    value = re.sub(r"[^\w\-\u0080-\uffff]+", "-", title, flags=re.UNICODE).strip("-_")
    value = value.lower()[:80]
    # XHTML IDs are XML names in EPUB content documents; prefix a numeric
    # heading so the generated fragment remains valid in strict readers.
    if value and not re.match(r"[A-Za-z_\u0080-\uffff]", value[0]):
        value = "section-" + value
    return value


def _with_id(start_tag: str, anchor: str, replace_existing: bool) -> str:
    if replace_existing:
        return re.sub(
            r"(\bid\s*=\s*)([\"'])(.*?)\2",
            lambda m: f'{m.group(1)}{m.group(2)}{anchor}{m.group(2)}',
            start_tag,
            count=1,
            flags=re.IGNORECASE,
        )
    closing = "/>" if start_tag.rstrip().endswith("/>") else ">"
    pos = start_tag.rfind(closing)
    return start_tag[:pos] + f' id="{anchor}"' + start_tag[pos:]


def extract_headings(source: str, max_level: int = 6) -> tuple[list[Heading], str]:
    parser = _HeadingParser(source, max_level)
    parser.feed(source)
    parser.close()
    # Apply from right to left, so all offsets remain valid.
    updated = source
    for start, end, replacement in sorted(parser.replacements, reverse=True):
        updated = updated[:start] + replacement + updated[end:]
    return parser.headings, updated


def document_title(source: str) -> str:
    match = re.search(r"<title\b[^>]*>(.*?)</title\s*>", source, flags=re.I | re.S)
    return _clean_title(re.sub(r"<[^>]+>", " ", match.group(1))) if match else ""


def count_page_markers(source: str) -> int:
    """Return the number of explicit printed-page markers in an XHTML file.

    Reflowable EPUBs do not have intrinsic page numbers.  A page list is only
    meaningful when the publisher included markers such as
    ``epub:type="pagebreak"`` or ``role="doc-pagebreak"``.  This deliberately
    detects markers without treating every element whose class happens to
    contain the word ``page`` as a printed page.
    """
    marker_count = 0
    for match in re.finditer(r"<[^>]+>", source, flags=re.I | re.S):
        tag = match.group(0)
        epub_type = re.search(r"\bepub:type\s*=\s*([\"'])(.*?)\1", tag, flags=re.I | re.S)
        role = re.search(r"\brole\s*=\s*([\"'])(.*?)\1", tag, flags=re.I | re.S)
        if epub_type and re.search(r"(?:^|\s)pagebreak(?:\s|$)", epub_type.group(2), flags=re.I):
            marker_count += 1
        elif role and re.search(r"(?:^|\s)(?:doc-)?pagebreak(?:\s|$)", role.group(2), flags=re.I):
            marker_count += 1
    return marker_count


def extract_page_markers(source: str) -> list[PageMarker]:
    """Extract page markers that can be linked from an EPUB page list.

    A marker must have an existing ``id`` because changing page-marker markup
    would risk altering the book's layout.  Labels come from ``title`` or
    ``aria-label``; a numeric suffix in the id is used as a fallback.
    """
    markers: list[PageMarker] = []
    for match in re.finditer(r"<([A-Za-z][\w:.-]*)\b([^>]*)>", source, flags=re.I | re.S):
        attrs = match.group(2)
        epub_type = re.search(r"\bepub:type\s*=\s*([\"'])(.*?)\1", attrs, flags=re.I | re.S)
        role = re.search(r"\brole\s*=\s*([\"'])(.*?)\1", attrs, flags=re.I | re.S)
        is_marker = bool(
            epub_type and re.search(r"(?:^|\s)pagebreak(?:\s|$)", epub_type.group(2), flags=re.I)
        ) or bool(
            role and re.search(r"(?:^|\s)(?:doc-)?pagebreak(?:\s|$)", role.group(2), flags=re.I)
        )
        if not is_marker:
            continue
        id_match = re.search(r"\bid\s*=\s*([\"'])(.*?)\1", attrs, flags=re.I | re.S)
        if not id_match or not id_match.group(2).strip():
            continue
        label_match = re.search(r"\b(?:title|aria-label)\s*=\s*([\"'])(.*?)\1", attrs, flags=re.I | re.S)
        label = label_match.group(2).strip() if label_match else ""
        if not label:
            number = re.search(r"(?:page|p)[-_ ]*(\d+)", id_match.group(2), flags=re.I)
            label = number.group(1) if number else id_match.group(2).strip()
        markers.append(PageMarker(label, id_match.group(2).strip()))
    return markers
