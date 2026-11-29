"""Generate and update detailed tables of contents in EPUB books."""

from .editor import TocResult, update_epub

__all__ = ["TocResult", "update_epub"]
__version__ = "0.1.0"
