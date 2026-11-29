# EPUB TOC Editor

这个工具读取 EPUB 正文中的 `h1` 到 `h6` 标题，自动建立章节、大标题和小标题目录。可以把目录写回 EPUB，也可以导出带固定页码、可点击目录和侧边栏书签的 PDF。

## GitHub 开源参考

实现参考了以下成熟开源项目的格式处理方式：

- [aerkalov/ebooklib](https://github.com/aerkalov/ebooklib)：Python EPUB 读写库，参考其 OPF、spine 和 manifest 的组织方式。
- [w3c/epubcheck](https://github.com/w3c/epubcheck)：W3C EPUB 规范校验器，目录输出遵循其对 Nav、NCX 和包文档的要求。
- [kovidgoyal/calibre](https://github.com/kovidgoyal/calibre)：开源电子书工具集，参考其对 EPUB 2/3 兼容性的处理思路。

EPUB 目录编辑使用 Python 标准库实现，上述项目作为格式处理的参考。PDF 导出基于开源 [ReportLab](https://github.com/MrBitBucket/reportlab-mirror) 的 Platypus 排版和 `TableOfContents` 开发，使用多轮排版计算最终页码。转换在本地完成，不需要上传书籍或使用外部服务。

## 使用

项目使用 [uv](https://docs.astral.sh/uv/) 管理 Python 环境和依赖。首次运行先同步环境：

```bash
uv sync
```

### 导出 PDF（需要固定目录页码时使用）

```bash
# 输出 book.pdf，保留输入 EPUB
uv run epub-toc-editor book.epub --pdf

# 指定输出路径
uv run epub-toc-editor 芒格之道.epub --pdf -o 芒格之道.pdf

# 目录收录 h1-h3；其余标题仍保留在正文中
uv run epub-toc-editor book.epub --pdf --max-level 3 -o result.pdf

# 嵌入自己提供的中文 TrueType 字体
uv run epub-toc-editor book.epub --pdf --font /path/to/chinese-font.ttf
```

PDF 使用 A4 纸张和统一的中文正文样式重新排版。输出包括书名页、完整目录、正文、每页页脚页码和 PDF 书签。目录页本身也计入总页数：程序反复排版直到目录页码稳定，再保存最终 PDF。目录文字和页码都可以点击，跳转到对应标题的位置。

这里的页码是**新生成 PDF 的实际页码**，不对应纸质书页码。同一章中的不同标题按实际位置显示页码；两个标题确实位于同一 PDF 页面时，显示相同页码是正常的。

当前 PDF 导出保留正文文本、标题顺序和 EPUB 内部的栅格图片；按 `guide` 标记的旧目录页和 Sigil 生成的旧目录页会跳过。它采用统一排版，不完整还原原 EPUB 的 CSS、表格网格、数学公式、SVG 矢量图或脚注链接。复杂图文书需要进一步适配。

默认使用非嵌入的 PDF 中文字体 `STSong-Light`，由阅读器提供或替代字体。需要跨设备保持字体一致时，使用 `--font` 指定覆盖书中字符的中文 `.ttf` 文件，程序会将其嵌入 PDF。`--pdf` 不支持 `--dry-run` 或 `--json`。

### 更新 EPUB 目录

```bash
# 输出为 book.toc.epub，原文件不变
uv run epub-toc-editor book.epub

# 指定输出路径
uv run epub-toc-editor book.epub -o book-with-toc.epub

# 只分析目录，不写文件
uv run epub-toc-editor book.epub --dry-run --json

# 只收录 h1-h3
uv run epub-toc-editor book.epub --max-level 3 -o result.epub
```

每个正文 XHTML 文件中的标题都会得到稳定的锚点 ID；缺少 ID 的标题会自动添加，重复 ID 会自动加后缀。没有标题的正文页会使用 `<title>` 或文件名作为章节目录项。原 EPUB 内的其他资源会原样复制。

EPUB 的阅读器页码由排版引擎动态计算，可重排 EPUB 本身没有固定页码。只有原书提供了 `epub:type="pagebreak"` 或 `role="doc-pagebreak"` 等印刷页码标记时，页码才有可靠来源；工具会识别这些标记并生成 EPUB 3 `page-list` 和 NCX `pageList`，同时在 JSON 中报告 `page_numbers_available`。没有这些标记时，目录链接仍然会精确跳到标题位置，但同一 XHTML 文件内的多个标题可能在阅读器目录中显示相同的章节页，这是 EPUB 格式限制，不能根据标题文本推算出真实页码。

## 目录规则

- 按 OPF `spine` 的阅读顺序扫描正文，跳过 `linear="no"` 和已有 `nav` 属性的文件。
- 标题级别直接映射到目录层级：`h1` 是章节，`h2` 是其下的大标题，依次到 `h6`。
- 标题级别跳跃时保留作者写的级别，同时根据最近的上级标题建立树结构。
- 同时更新 EPUB 3 Nav 文档与 EPUB 2 NCX；已有的 Nav/NCX 会复用，不会重复添加 manifest 项。

## 开发与测试

```bash
uv run python -m unittest discover -v
```

项目要求 Python 3.9+，依赖通过 `pyproject.toml` 声明并使用 `uv.lock` 锁定。运行时依赖 ReportLab；开发依赖 PyMuPDF 用于检查 PDF 文字、目录页码、链接和图片。`uv sync` 默认安装开发依赖；仅使用工具时可以执行 `uv sync --no-dev`。添加开发依赖时使用 `uv add --dev <package>`，添加运行时依赖时使用 `uv add <package>`。
