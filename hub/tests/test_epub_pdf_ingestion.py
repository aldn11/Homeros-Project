from __future__ import annotations

import io
from pathlib import Path

import pymupdf
import pytest
from ebooklib import epub
from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.ingestion.epub_parser import parse_epub_document
from homeros_hub.ingestion.pdf_parser import (
    SCANNED_PDF_ERROR_MESSAGE,
    parse_pdf_document,
)
from homeros_hub.ingestion.router import (
    EmptyDocumentError,
    IngestionError,
    ingest_document,
)
from homeros_hub.main import create_app


def _build_epub_bytes(chapters: list[tuple[str, str]]) -> bytes:
    """Programmatically build a valid EPUB in memory using ebooklib."""
    book = epub.EpubBook()
    book.set_identifier("homeros-test-epub")
    book.set_title("Homeros Test Book")
    book.set_language("en")

    spine: list[object] = ["nav"]
    toc: list[epub.EpubHtml] = []

    for idx, (filename, html_body) in enumerate(chapters, start=1):
        item = epub.EpubHtml(
            title=f"Item {idx}",
            file_name=filename,
            lang="en",
        )
        item.content = f"<html><body>{html_body}</body></html>"
        book.add_item(item)
        spine.append(item)
        toc.append(item)

    book.toc = toc
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine

    buf = io.BytesIO()
    epub.write_epub(buf, book)
    return buf.getvalue()


def _build_standard_pdf_bytes(paragraphs: list[str]) -> bytes:
    """Programmatically build a standard single-column PDF using PyMuPDF."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)  # US Letter
    y = 72
    for text in paragraphs:
        rect = pymupdf.Rect(72, y, 540, y + 80)
        page.insert_textbox(rect, text, fontsize=11)
        y += 90
    data = doc.tobytes()
    doc.close()
    return data


def _build_two_column_academic_pdf_bytes() -> bytes:
    """Build a two-column PDF with running header/footer inside the 7% margins."""
    doc = pymupdf.open()
    width, height = 612, 792
    page = doc.new_page(width=width, height=height)

    # Top running header inside top 7% (7% of 792 = 55.44 pt)
    page.insert_textbox(
        pymupdf.Rect(72, 12, 540, 40),
        "JOURNAL OF ANCIENT NARRATIVES VOL 42 RUNNING HEADER",
        fontsize=9,
    )

    # Bottom running footer / page number inside bottom 7% (y > 736.56 pt)
    page.insert_textbox(
        pymupdf.Rect(72, 750, 540, 780),
        "Copyright 2026 Academic Press Page 17",
        fontsize=9,
    )

    # Left column blocks (top to bottom)
    page.insert_textbox(
        pymupdf.Rect(50, 120, 280, 240),
        "LEFT_COL_TOP: The first column introduces the classical oral tradition in Greece.",
        fontsize=11,
    )
    page.insert_textbox(
        pymupdf.Rect(50, 320, 280, 440),
        "LEFT_COL_BOTTOM: The left column continues with metrical structure and cadence.",
        fontsize=11,
    )

    # Right column blocks (top to bottom), placed at same vertical positions as left column
    page.insert_textbox(
        pymupdf.Rect(330, 120, 560, 240),
        "RIGHT_COL_TOP: The second column begins only after the left column finishes.",
        fontsize=11,
    )
    page.insert_textbox(
        pymupdf.Rect(330, 320, 560, 440),
        "RIGHT_COL_BOTTOM: Finally the right column concludes the comparative analysis.",
        fontsize=11,
    )

    data = doc.tobytes()
    doc.close()
    return data


def _build_empty_image_only_pdf_bytes() -> bytes:
    """Build a PDF with zero extractable text (blank/image-only page)."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Draw a vector rectangle (simulating scanned image content with no text layer)
    page.draw_rect(pymupdf.Rect(100, 100, 500, 500), color=(0, 0, 0), fill=(0.9, 0.9, 0.9))
    data = doc.tobytes()
    doc.close()
    return data


def test_epub_parser_extracts_spine_order_headings_and_chapter_fallback() -> None:
    epub_bytes = _build_epub_bytes(
        [
            (
                "ch1.xhtml",
                "<h1>Book I: The Departure</h1>"
                "<p>Sing in me, Muse, and through me tell the story of that man.</p>",
            ),
            (
                "ch2.xhtml",
                "<h2>Book II: The Voyage</h2>"
                "<p>Dawn spread her rosy fingers across the eastern horizon.</p>",
            ),
            (
                "ch3.xhtml",
                "<p>This chapter has no heading tag and should fall back to Chapter 3.</p>",
            ),
        ]
    )

    chapters = parse_epub_document(epub_bytes)

    assert len(chapters) == 3
    assert chapters[0].title == "Book I: The Departure"
    assert "Sing in me, Muse" in chapters[0].text
    assert chapters[1].title == "Book II: The Voyage"
    assert "Dawn spread her rosy fingers" in chapters[1].text
    assert chapters[2].title == "Chapter 3"
    assert "fall back to Chapter 3" in chapters[2].text


def test_pdf_parser_standard_mode_extracts_linear_text() -> None:
    pdf_bytes = _build_standard_pdf_bytes(
        [
            "FIRST_PARAGRAPH: The ship sailed smoothly out of the harbor at sunrise.",
            "SECOND_PARAGRAPH: A steady breeze guided the crew toward the open sea.",
        ]
    )

    chapters = parse_pdf_document(pdf_bytes, pdf_mode="standard", fallback_title="Voyage Notes")

    assert len(chapters) == 1
    assert chapters[0].title == "Voyage Notes"
    first_pos = chapters[0].text.index("FIRST_PARAGRAPH")
    second_pos = chapters[0].text.index("SECOND_PARAGRAPH")
    assert first_pos < second_pos


def test_pdf_parser_academic_mode_strips_margins_and_orders_left_before_right() -> None:
    pdf_bytes = _build_two_column_academic_pdf_bytes()

    chapters = parse_pdf_document(pdf_bytes, pdf_mode="academic", fallback_title="Academic Paper")

    assert len(chapters) == 1
    text = chapters[0].text

    # Running header and footer in 7% top/bottom margins must be stripped
    assert "RUNNING HEADER" not in text
    assert "Academic Press Page 17" not in text

    # Left column must be read completely before right column
    left_top = text.index("LEFT_COL_TOP")
    left_bottom = text.index("LEFT_COL_BOTTOM")
    right_top = text.index("RIGHT_COL_TOP")
    right_bottom = text.index("RIGHT_COL_BOTTOM")
    assert left_top < left_bottom < right_top < right_bottom


def test_pdf_parser_rejects_empty_or_scanned_pdf_with_exact_spec_message() -> None:
    empty_pdf = _build_empty_image_only_pdf_bytes()

    with pytest.raises(EmptyDocumentError) as exc_info:
        parse_pdf_document(empty_pdf, pdf_mode="standard", fallback_title="Scanned")

    assert str(exc_info.value) == SCANNED_PDF_ERROR_MESSAGE
    assert (
        str(exc_info.value)
        == "No extractable text found. Scanned/image-only PDFs are not supported in v1."
    )


def test_pdf_parser_rejects_under_20_alnum_chars() -> None:
    short_pdf = _build_standard_pdf_bytes(["Short 123."])

    with pytest.raises(EmptyDocumentError) as exc_info:
        parse_pdf_document(short_pdf, pdf_mode="standard", fallback_title="Tiny")

    assert str(exc_info.value) == SCANNED_PDF_ERROR_MESSAGE


def test_router_ingests_epub_and_pdf_modes() -> None:
    epub_bytes = _build_epub_bytes(
        [
            (
                "intro.xhtml",
                "<h1>Introduction</h1>"
                "<p>This is a valid EPUB introduction with plenty of readable words.</p>",
            )
        ]
    )
    epub_chapters = ingest_document(
        filename="odyssey.epub",
        content=epub_bytes,
        fallback_title="Odyssey",
    )
    assert len(epub_chapters) == 1
    assert epub_chapters[0].title == "Introduction"
    assert len(epub_chapters[0].chunks) >= 1

    pdf_bytes = _build_two_column_academic_pdf_bytes()
    pdf_chapters = ingest_document(
        filename="paper.pdf",
        content=pdf_bytes,
        fallback_title="Paper",
        pdf_mode="academic",
    )
    assert len(pdf_chapters) == 1
    joined = " ".join(pdf_chapters[0].chunks)
    assert "RUNNING HEADER" not in joined
    assert joined.index("LEFT_COL_BOTTOM") < joined.index("RIGHT_COL_TOP")

    with pytest.raises(IngestionError):
        ingest_document(
            filename="corrupt.pdf",
            content=b"not-a-pdf",
            fallback_title="Corrupt",
            pdf_mode="standard",
        )


def test_jobs_api_accepts_epub_and_pdf_and_rejects_scanned_pdf_422(tmp_path: Path) -> None:
    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app = create_app(settings=settings)

    base_data = {
        "engine": "mock",
        "voice_id": "af_heart",
        "voice_hash": "hash_123",
        "execution_mode": "dedicated",
    }

    try:
        with TestClient(app) as client:
            # 1. EPUB upload
            epub_bytes = _build_epub_bytes(
                [
                    ("c1.xhtml", "<h1>Canto One</h1><p>First chapter text for synthesis.</p>"),
                    ("c2.xhtml", "<p>Second chapter text without a heading tag.</p>"),
                ]
            )
            epub_res = client.post(
                "/api/v1/jobs",
                files={"file": ("odyssey.epub", epub_bytes, "application/epub+zip")},
                data={**base_data, "title": "Odyssey EPUB"},
            )
            assert epub_res.status_code == 201
            epub_job = epub_res.json()
            assert epub_job["source_format"] == "epub"
            assert epub_job["pdf_mode"] is None
            assert epub_job["total_chapters"] == 2
            assert [ch["title"] for ch in epub_job["chapters"]] == ["Canto One", "Chapter 2"]

            # 2. Academic PDF upload
            academic_pdf = _build_two_column_academic_pdf_bytes()
            pdf_res = client.post(
                "/api/v1/jobs",
                files={"file": ("..\\..\\nested/paper.pdf", academic_pdf, "application/pdf")},
                data={**base_data, "title": "Academic Study", "pdf_mode": "academic"},
            )
            assert pdf_res.status_code == 201
            pdf_job = pdf_res.json()
            assert pdf_job["source_format"] == "pdf"
            assert pdf_job["pdf_mode"] == "academic"
            assert pdf_job["source_filename"] == "paper.pdf"
            assert (tmp_path / "uploads" / pdf_job["id"] / "paper.pdf").exists()

            # 3. Scanned/image-only PDF returns 422 with exact spec message
            scanned_pdf = _build_empty_image_only_pdf_bytes()
            scanned_res = client.post(
                "/api/v1/jobs",
                files={"file": ("scanned.pdf", scanned_pdf, "application/pdf")},
                data={**base_data, "pdf_mode": "standard"},
            )
            assert scanned_res.status_code == 422
            assert scanned_res.json()["detail"] == (
                "No extractable text found. Scanned/image-only PDFs are not supported in v1."
            )

            # 4. Invalid pdf_mode returns 422
            bad_mode_res = client.post(
                "/api/v1/jobs",
                files={"file": ("study.pdf", academic_pdf, "application/pdf")},
                data={**base_data, "pdf_mode": "ocr"},
            )
            assert bad_mode_res.status_code == 422

            # 5. Long filename preserves extension without traversal
            long_name = "a" * 240 + ".pdf"
            long_res = client.post(
                "/api/v1/jobs",
                files={"file": (long_name, academic_pdf, "application/pdf")},
                data={**base_data, "pdf_mode": "standard"},
            )
            assert long_res.status_code == 201
            long_job = long_res.json()
            assert long_job["source_format"] == "pdf"
            assert long_job["source_filename"].endswith(".pdf")
            assert len(long_job["source_filename"]) <= 200

            # 6. Password-protected PDF and corrupted EPUB return 422 without orphan upload dirs
            uploads_root = tmp_path / "uploads"
            before_upload_dirs = set(uploads_root.iterdir()) if uploads_root.exists() else set()

            encrypted_doc = pymupdf.open()
            enc_page = encrypted_doc.new_page(width=612, height=792)
            enc_page.insert_textbox(
                pymupdf.Rect(72, 72, 540, 200),
                "Secret encrypted academic text that cannot be read without a password.",
                fontsize=11,
            )
            encrypted_bytes = encrypted_doc.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw="secret",
                owner_pw="owner",
            )
            encrypted_doc.close()

            enc_res = client.post(
                "/api/v1/jobs",
                files={"file": ("locked.pdf", encrypted_bytes, "application/pdf")},
                data={**base_data, "pdf_mode": "standard"},
            )
            assert enc_res.status_code == 422
            assert "password-protected" in enc_res.json()["detail"].lower()

            corrupt_epub_res = client.post(
                "/api/v1/jobs",
                files={"file": ("broken.epub", b"not-a-zip-archive", "application/epub+zip")},
                data=base_data,
            )
            assert corrupt_epub_res.status_code == 422
            assert "corrupted epub" in corrupt_epub_res.json()["detail"].lower()

            after_upload_dirs = set(uploads_root.iterdir()) if uploads_root.exists() else set()
            assert after_upload_dirs == before_upload_dirs
    finally:
        app.state.engine.dispose()
