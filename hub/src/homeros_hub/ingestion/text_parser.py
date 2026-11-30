from __future__ import annotations

import re
from dataclasses import dataclass

_TOP_HEADING_RE = re.compile(r"^\s{0,3}(#{1,2})\s+(.+?)\s*#*\s*$")
_SUB_HEADING_RE = re.compile(r"^\s{0,3}#{3,6}\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*```.*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_BLOCKQUOTE_RE = re.compile(r"^\s*>\s?")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_ITALIC_RE = re.compile(r"(\*\*\*|___)(.+?)\1")
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_ITALIC_RE = re.compile(r"(?<!\w)(\*|_)(.+?)\1(?!\w)")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


@dataclass(frozen=True)
class RawChapter:
    title: str
    text: str


def strip_markdown(text: str) -> str:
    """Strip Markdown formatting syntax while preserving readable text."""
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        if _FENCE_RE.match(raw_line) or _HR_RE.match(raw_line):
            cleaned_lines.append("")
            continue

        line = _BLOCKQUOTE_RE.sub("", raw_line)
        line = _SUB_HEADING_RE.sub(r"\1", line)
        line = _LIST_MARKER_RE.sub("", line)
        line = _IMAGE_RE.sub(lambda m: m.group(1).strip(), line)
        line = _LINK_RE.sub(r"\1", line)
        line = _INLINE_CODE_RE.sub(r"\1", line)
        line = _BOLD_ITALIC_RE.sub(r"\2", line)
        line = _BOLD_RE.sub(r"\2", line)
        line = _ITALIC_RE.sub(r"\2", line)
        line = _STRIKE_RE.sub(r"\1", line)
        line = _MULTI_SPACE_RE.sub(" ", line).strip()
        cleaned_lines.append(line)

    # Collapse excessive blank lines while preserving paragraph breaks.
    result = "\n".join(cleaned_lines)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def parse_text_document(
    text: str,
    *,
    source_format: str,
    fallback_title: str = "Chapter 1",
) -> list[RawChapter]:
    """Parse `.md` or `.txt` into ordered chapters.

    Splits on top-level Markdown headings (`#` / `##`) when present; otherwise
    returns a single chapter.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    default_title = fallback_title.strip() or "Chapter 1"

    sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_lines: list[str] = []
    in_code_fence = False

    for line in normalized.split("\n"):
        if _FENCE_RE.match(line):
            in_code_fence = not in_code_fence
            current_lines.append(line)
            continue

        heading_match = None if in_code_fence else _TOP_HEADING_RE.match(line)
        if heading_match is not None:
            if current_title is not None or any(item.strip() for item in current_lines):
                sections.append((current_title or default_title, current_lines))
            heading_text = strip_markdown(heading_match.group(2))
            current_title = heading_text or f"Chapter {len(sections) + 1}"
            current_lines = []
        else:
            current_lines.append(line)

    if current_title is not None or any(item.strip() for item in current_lines):
        sections.append((current_title or default_title, current_lines))

    if not sections:
        return []

    chapters: list[RawChapter] = []
    for title, lines in sections:
        raw_body = "\n".join(lines).strip()
        body = strip_markdown(raw_body) if source_format == "md" else raw_body
        if body:
            chapters.append(RawChapter(title=title, text=body))

    return chapters
