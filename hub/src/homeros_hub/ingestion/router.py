from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from homeros_hub.ingestion.chunker import chunk_text
from homeros_hub.ingestion.epub_parser import parse_epub_document
from homeros_hub.ingestion.errors import (
    EmptyDocumentError,
    IngestionError,
    UnsupportedFormatError,
)
from homeros_hub.ingestion.pdf_parser import parse_pdf_document
from homeros_hub.ingestion.text_parser import parse_text_document

SUPPORTED_FORMATS = frozenset({"epub", "md", "pdf", "txt"})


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
    pdf_mode: str | None = None,
) -> list[IngestedChapter]:
    source_format = detect_source_format(filename)

    if source_format == "epub":
        raw_chapters = parse_epub_document(content)
    elif source_format == "pdf":
        raw_chapters = parse_pdf_document(
            content,
            pdf_mode=pdf_mode or "standard",
            fallback_title=fallback_title,
        )
    else:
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


__all__ = [
    "EmptyDocumentError",
    "IngestedChapter",
    "IngestionError",
    "SUPPORTED_FORMATS",
    "UnsupportedFormatError",
    "detect_source_format",
    "ingest_document",
]
