from __future__ import annotations

import re

import pymupdf

from homeros_hub.ingestion.errors import EmptyDocumentError, IngestionError
from homeros_hub.ingestion.text_parser import RawChapter

SCANNED_PDF_ERROR_MESSAGE = (
    "No extractable text found. Scanned/image-only PDFs are not supported in v1."
)
VALID_PDF_MODES = frozenset({"standard", "academic"})
ACADEMIC_MARGIN_RATIO = 0.07
MIN_EXTRACTABLE_ALNUM_CHARS = 20

_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


def _clean_block_text(raw: str) -> str:
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
    return " ".join(line for line in lines if line).strip()


def _extract_standard_page_blocks(page: pymupdf.Page) -> list[str]:
    blocks = page.get_text("blocks", sort=True)
    texts: list[str] = []
    for block in blocks:
        # block tuple: (x0, y0, x1, y1, text, block_no, block_type)
        if len(block) < 7 or block[6] != 0:
            continue
        cleaned = _clean_block_text(str(block[4]))
        if cleaned:
            texts.append(cleaned)
    return texts


def _extract_academic_page_blocks(page: pymupdf.Page) -> list[str]:
    rect = page.rect
    margin_y = rect.height * ACADEMIC_MARGIN_RATIO
    clip = pymupdf.Rect(rect.x0, rect.y0 + margin_y, rect.x1, rect.y1 - margin_y)
    raw_blocks = page.get_text("blocks", clip=clip)

    mid_x = rect.x0 + (rect.width / 2.0)
    span_tolerance = rect.width * 0.05

    full_width: list[tuple[float, float, str]] = []
    left_col: list[tuple[float, float, str]] = []
    right_col: list[tuple[float, float, str]] = []

    for block in raw_blocks:
        if len(block) < 7 or block[6] != 0:
            continue
        cleaned = _clean_block_text(str(block[4]))
        if not cleaned:
            continue

        x0, y0, x1, _y1 = float(block[0]), float(block[1]), float(block[2]), float(block[3])
        if x0 < (mid_x - span_tolerance) and x1 > (mid_x + span_tolerance):
            full_width.append((y0, x0, cleaned))
        elif ((x0 + x1) / 2.0) < mid_x:
            left_col.append((y0, x0, cleaned))
        else:
            right_col.append((y0, x0, cleaned))

    full_width.sort(key=lambda item: (item[0], item[1]))
    left_col.sort(key=lambda item: (item[0], item[1]))
    right_col.sort(key=lambda item: (item[0], item[1]))

    if not full_width:
        return [item[2] for item in left_col] + [item[2] for item in right_col]

    # Partition column blocks into vertical bands separated by full-width blocks
    # (e.g., paper title/abstract above two-column body).
    ordered: list[str] = []
    left_idx = 0
    right_idx = 0

    for fw_y0, _fw_x0, fw_text in full_width:
        while left_idx < len(left_col) and left_col[left_idx][0] < fw_y0:
            ordered.append(left_col[left_idx][2])
            left_idx += 1
        while right_idx < len(right_col) and right_col[right_idx][0] < fw_y0:
            ordered.append(right_col[right_idx][2])
            right_idx += 1
        ordered.append(fw_text)

    while left_idx < len(left_col):
        ordered.append(left_col[left_idx][2])
        left_idx += 1
    while right_idx < len(right_col):
        ordered.append(right_col[right_idx][2])
        right_idx += 1

    return ordered


def parse_pdf_document(
    content: bytes,
    *,
    pdf_mode: str = "standard",
    fallback_title: str = "Chapter 1",
) -> list[RawChapter]:
    """Extract text from a PDF in `standard` (linear) or `academic` (two-column) mode.

    Raises `EmptyDocumentError` with the spec scanned-PDF message when fewer
    than 20 alphanumeric characters are extracted.
    """
    normalized_mode = (pdf_mode or "standard").strip().lower()
    if normalized_mode not in VALID_PDF_MODES:
        supported = ", ".join(sorted(VALID_PDF_MODES))
        raise IngestionError(
            f"Unsupported pdf_mode '{pdf_mode}'. Supported modes: {supported}."
        )

    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise IngestionError("Invalid or corrupted PDF file.") from exc

    page_texts: list[str] = []
    try:
        if doc.needs_pass:
            raise IngestionError("Password-protected PDFs are not supported.")
        for page in doc:
            blocks = (
                _extract_academic_page_blocks(page)
                if normalized_mode == "academic"
                else _extract_standard_page_blocks(page)
            )
            if blocks:
                page_texts.append("\n\n".join(blocks))
    except IngestionError:
        raise
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise IngestionError("Invalid or corrupted PDF file.") from exc
    finally:
        doc.close()

    full_text = "\n\n".join(page_texts).strip()
    alnum_count = sum(1 for ch in full_text if ch.isalnum())
    if alnum_count < MIN_EXTRACTABLE_ALNUM_CHARS:
        raise EmptyDocumentError(SCANNED_PDF_ERROR_MESSAGE)

    title = fallback_title.strip() or "Chapter 1"
    return [RawChapter(title=title, text=full_text)]
