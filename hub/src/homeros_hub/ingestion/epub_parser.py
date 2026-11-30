from __future__ import annotations

import re
import tempfile
import zipfile
from pathlib import Path

import ebooklib
from bs4 import BeautifulSoup
from ebooklib import epub

from homeros_hub.ingestion.errors import IngestionError
from homeros_hub.ingestion.text_parser import RawChapter

_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")


def _clean_html_text(text: str) -> str:
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    joined = "\n".join(lines)
    return _EXCESS_NEWLINES_RE.sub("\n\n", joined).strip()


def _is_nav_document(item: object, soup: BeautifulSoup) -> bool:
    if isinstance(item, epub.EpubNav):
        return True
    nav_tags = soup.find_all("nav")
    if nav_tags:
        for nav in nav_tags:
            epub_type = str(nav.get("epub:type", "") or "").lower()
            role = str(nav.get("role", "") or "").lower()
            if "toc" in epub_type or "toc" in role:
                # If the document only contains a TOC nav, treat it as navigation.
                body = soup.body or soup
                clone = BeautifulSoup(str(body), "html.parser")
                for tag in clone.find_all("nav"):
                    tag.decompose()
                if not clone.get_text(strip=True):
                    return True
    return False


def parse_epub_document(content: bytes) -> list[RawChapter]:
    """Extract chapters from an EPUB in spine reading order.

    Uses `ebooklib` + `BeautifulSoup`, preserving `h1`/`h2` titles when
    available and falling back to `Chapter N`.
    """
    try:
        with tempfile.NamedTemporaryFile(suffix=".epub") as tmp:
            tmp.write(content)
            tmp.flush()
            book = epub.read_epub(str(Path(tmp.name)), options={"ignore_ncx": True})
    except (zipfile.BadZipFile, epub.EpubException, KeyError, OSError, ValueError) as exc:
        raise IngestionError("Invalid or corrupted EPUB file.") from exc
    except Exception as exc:
        # Guard against malformed XML/OPF structures inside broken EPUB archives (e.g. lxml errors).
        raise IngestionError("Invalid or corrupted EPUB file.") from exc

    chapters: list[RawChapter] = []
    seen_ids: set[str] = set()

    for spine_entry in book.spine:
        item_id = spine_entry[0] if isinstance(spine_entry, tuple) else str(spine_entry)
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        item = book.get_item_with_id(item_id)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue

        soup = BeautifulSoup(item.get_content(), "html.parser")
        if _is_nav_document(item, soup):
            continue

        for tag in soup(["script", "style", "noscript", "svg", "head"]):
            tag.decompose()

        heading_tag = soup.find(["h1", "h2"])
        heading_title = ""
        if heading_tag is not None:
            heading_title = _MULTI_SPACE_RE.sub(" ", heading_tag.get_text(" ", strip=True)).strip()
            heading_tag.decompose()

        body_root = soup.body or soup
        body_text = _clean_html_text(body_root.get_text("\n"))
        if not body_text:
            continue

        chapter_number = len(chapters) + 1
        title = heading_title or f"Chapter {chapter_number}"
        chapters.append(RawChapter(title=title, text=body_text))

    return chapters
