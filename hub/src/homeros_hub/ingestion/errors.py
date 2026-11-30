from __future__ import annotations


class IngestionError(ValueError):
    """Base error raised when a document cannot be ingested."""


class UnsupportedFormatError(IngestionError):
    """Raised when the uploaded file extension is not supported."""


class EmptyDocumentError(IngestionError):
    """Raised when ingestion produces zero valid text chunks."""
