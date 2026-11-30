from __future__ import annotations

import re

TARGET_MIN_CHARS = 200
TARGET_MAX_CHARS = 350
HARD_MAX_CHARS = 400

_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?;:])\s+")
_ROMAN_NUMERAL_RE = re.compile(
    r"^(?=[IVXLCDM]+$)M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$",
    re.IGNORECASE,
)
_ALNUM_RE = re.compile(r"[A-Za-z0-9]")


def is_noise_chunk(text: str) -> bool:
    """Return True for empty, punctuation-only, or isolated Roman-numeral chunks."""
    stripped = text.strip()
    if not stripped:
        return True
    if not _ALNUM_RE.search(stripped):
        return True

    # Strip surrounding punctuation to check for isolated Roman numerals (e.g., "IV", "XII.").
    core = stripped.strip(" \t\r\n.,;:!?-—–()[]\"'")
    if not core:
        return True
    if _ROMAN_NUMERAL_RE.match(core) and len(core) <= 10:
        return True
    return False


def _split_overlong_segment(segment: str, hard_max: int = HARD_MAX_CHARS) -> list[str]:
    """Split a segment exceeding `hard_max` on word boundaries (or hard cut)."""
    words = segment.split()
    if not words:
        return []

    parts: list[str] = []
    current = ""

    for word in words:
        if len(word) > hard_max:
            if current:
                parts.append(current)
                current = ""
            for start in range(0, len(word), hard_max):
                parts.append(word[start : start + hard_max])
            continue

        candidate = f"{current} {word}".strip() if current else word
        if len(candidate) <= hard_max:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = word

    if current:
        parts.append(current)
    return parts


def _split_into_segments(paragraph: str, hard_max: int = HARD_MAX_CHARS) -> list[str]:
    segments: list[str] = []
    for line in paragraph.splitlines():
        cleaned = re.sub(r"\s+", " ", line).strip()
        if not cleaned:
            continue
        for piece in _CLAUSE_SPLIT_RE.split(cleaned):
            piece = piece.strip()
            if not piece:
                continue
            if len(piece) <= hard_max:
                segments.append(piece)
            else:
                segments.extend(_split_overlong_segment(piece, hard_max=hard_max))
    return segments


def chunk_text(
    text: str,
    *,
    target_min: int = TARGET_MIN_CHARS,
    target_max: int = TARGET_MAX_CHARS,
    hard_max: int = HARD_MAX_CHARS,
) -> list[str]:
    """Split text into synthesis-friendly chunks (200-350 char target, max 400)."""
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    chunks: list[str] = []

    for paragraph in paragraphs:
        segments = _split_into_segments(paragraph, hard_max=hard_max)
        if not segments:
            continue

        buffer = ""
        for segment in segments:
            if not buffer:
                buffer = segment
                continue

            combined = f"{buffer} {segment}"
            if len(combined) <= target_max:
                buffer = combined
            elif len(buffer) < target_min and len(combined) <= hard_max:
                buffer = combined
            else:
                if not is_noise_chunk(buffer):
                    chunks.append(buffer)
                buffer = segment

        if buffer and not is_noise_chunk(buffer):
            chunks.append(buffer)

    return chunks
