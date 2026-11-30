from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from homeros_hub.ingestion.chunker import chunk_text
from homeros_hub.ingestion.text_parser import parse_text_document

SUPPORTED_FORMATS = frozenset({"md", "txt"})


class IngestionError(ValueError):
    """Base error raised when a document cannot be ingested."""


class UnsupportedFormatError(IngestionError):
    """Raised when the uploaded file extension is not supported."""


class EmptyDocumentError(IngestionError):
    """Raised when ingestion produces zero valid text chunks."""


@dataclass(frozen=True)
class IngestedChapter:
    title: str
    chunks: list[str]


def detect_source_format(filename: str) -> str:
    ext = Path(filename).suffix.lower().lstrip(".")
    if ext not in SUPPORTED_FORMATS:
        supported_list = ", ".join(f".{fmt}" for fmt in sorted(SUPPORTED_FORMATS))
        raise UnsupportedFormatError(
            f"Unsupported file format '.{ext or 'unknown'}'. Supported formats: {supported_list}."
        )
    return ext


def ingest_document(
    *,
    filename: str,
    content: bytes,
    fallback_title: str,
) -> list[IngestedChapter]:
    source_format = detect_source_format(filename)
    try:
        decoded = content.decode("utf-8")
    except UnicodeDecodeError:
        decoded = content.decode("utf-8", errors="replace")

    raw_chapters = parse_text_document(
        decoded,
        source_format=source_format,
        fallback_title=fallback_title,
    )

    ingested: list[IngestedChapter] = []
    for raw_chapter in raw_chapters:
        chunks = chunk_text(raw_chapter.text)
        if chunks:
            ingested.append(IngestedChapter(title=raw_chapter.title, chunks=chunks))

    if not ingested:
        raise EmptyDocumentError("No extractable text found in the uploaded document.")

    return ingested
