"""Command line interface for :mod:`epub_toc_editor`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .editor import update_epub
from .pdf import export_epub_to_pdf


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="epub-toc-editor",
        description="根据 EPUB 正文中的 h1-h6 标题更新 EPUB 目录，或导出带页码目录的 PDF。",
    )
    parser.add_argument("input", type=Path, help="输入 .epub 文件")
    parser.add_argument(
        "-o", "--output", type=Path,
        help="输出文件；默认 <name>.toc.epub，--pdf 时默认 <name>.pdf",
    )
    parser.add_argument(
        "--max-level", type=int, choices=range(1, 7), metavar="1-6", default=6,
        help="目录最多收录的标题级别（默认 6；PDF 中其余标题仍保留在正文）",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只分析并输出目录，不写 EPUB 文件",
    )
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="以 JSON 输出目录",
    )
    parser.add_argument(
        "--pdf", action="store_true", help="输出固定版式 PDF，并生成与最终 PDF 页面对应的页码目录",
    )
    parser.add_argument(
        "--font", type=Path, help="PDF 嵌入的 TrueType 字体文件（可选；默认使用非嵌入中文字体 STSong-Light）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.pdf and (args.dry_run or args.as_json):
        print("错误：--pdf 不支持 --dry-run 或 --json。", file=sys.stderr)
        return 2
    if args.font and not args.pdf:
        print("错误：--font 仅用于 --pdf 导出。", file=sys.stderr)
        return 2
    if not args.input.is_file():
        print(f"错误：找不到输入文件：{args.input}", file=sys.stderr)
        return 2
    output = args.output
    if output is None and not args.dry_run:
        output = args.input.with_name(f"{args.input.stem}.pdf" if args.pdf else f"{args.input.stem}.toc.epub")
    try:
        if args.pdf:
            page_count = export_epub_to_pdf(args.input, output, font_path=args.font, max_level=args.max_level)
            print(f"已生成固定版式 PDF：{output}（共 {page_count} 页）")
            return 0
        result = update_epub(args.input, output, max_level=args.max_level, dry_run=args.dry_run)
    except Exception as exc:  # CLI should give a useful message instead of a traceback by default.
        print(f"处理失败：{exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"发现 {result.heading_count} 个标题，生成 {result.entry_count} 个目录项。")
        if result.page_marker_count == 0:
            print("提示：此 EPUB 没有印刷页码标记，阅读器无法为同一 XHTML 章节中的小标题提供真实页码；目录链接仍会定位到对应标题。")
        else:
            print(f"检测到 {result.page_marker_count} 个印刷页码标记。")
        if result.output:
            print(f"已写入：{result.output}")
        for entry in result.entries:
            print("  " * entry.depth + f"- {entry.title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
