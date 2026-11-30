from __future__ import annotations

import pytest

from homeros_hub.ingestion.chunker import chunk_text, is_noise_chunk
from homeros_hub.ingestion.router import (
    EmptyDocumentError,
    UnsupportedFormatError,
    ingest_document,
)
from homeros_hub.ingestion.text_parser import parse_text_document, strip_markdown


def test_strip_markdown_removes_formatting_and_preserves_readable_text() -> None:
    raw = (
        "This is **bold**, *italic*, __underlined__, and `inline_code`.\n"
        "Read [the Odyssey](https://example.com/odyssey) and see ![Greek ship](ship.png).\n"
        "> Quoted wisdom from ancient mariners.\n"
        "- First item\n"
        "* Second item\n"
        "---\n"
        "Final sentence."
    )
    cleaned = strip_markdown(raw)

    assert "**" not in cleaned
    assert "`" not in cleaned
    assert "https://example.com/odyssey" not in cleaned
    assert "ship.png" not in cleaned
    assert "---" not in cleaned
    assert "This is bold, italic, underlined, and inline_code." in cleaned
    assert "Read the Odyssey" in cleaned
    assert "Quoted wisdom from ancient mariners." in cleaned
    assert "First item" in cleaned
    assert "Second item" in cleaned
    assert "Final sentence." in cleaned


def test_parse_markdown_splits_chapters_by_h1_and_h2_headings() -> None:
    md = (
        "# Chapter One: The Departure\n\n"
        "The **ships** left Ithaca at dawn with steady wind.\n\n"
        "## Chapter Two: The Storm\n\n"
        "Dark clouds gathered over the wine-dark sea.\n"
        "### A Minor Subheading\n"
        "The oarsmen held firm through the gale.\n"
    )
    chapters = parse_text_document(md, source_format="md", fallback_title="Odyssey")

    assert len(chapters) == 2
    assert chapters[0].title == "Chapter One: The Departure"
    assert "The ships left Ithaca at dawn" in chapters[0].text
    assert chapters[1].title == "Chapter Two: The Storm"
    assert "Dark clouds gathered over the wine-dark sea." in chapters[1].text
    assert "A Minor Subheading" in chapters[1].text
    assert "The oarsmen held firm through the gale." in chapters[1].text


def test_parse_plain_text_without_headings_returns_single_chapter() -> None:
    txt = "Call me Ishmael. Some years ago, never mind how long precisely."
    chapters = parse_text_document(txt, source_format="txt", fallback_title="Moby Dick")

    assert len(chapters) == 1
    assert chapters[0].title == "Moby Dick"
    assert chapters[0].text == txt


def test_chunker_targets_200_to_350_chars_and_never_exceeds_400() -> None:
    sentences = [
        f"Sentence number {i} describes the long voyage across the Aegean Sea in vivid detail."
        for i in range(1, 20)
    ]
    paragraph = " ".join(sentences)

    chunks = chunk_text(paragraph)

    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk) <= 400
    # All non-final chunks should be near or within the 200-350 target range
    for chunk in chunks[:-1]:
        assert len(chunk) >= 180


def test_chunker_splits_overlong_sentence_under_400_chars() -> None:
    long_clause = " ".join(["odyssey"] * 80)  # ~640 chars with no punctuation
    chunks = chunk_text(long_clause)

    assert len(chunks) >= 2
    assert all(len(c) <= 400 for c in chunks)
    assert " ".join(chunks) == long_clause


def test_chunker_filters_noise_chunks() -> None:
    assert is_noise_chunk("") is True
    assert is_noise_chunk("   ") is True
    assert is_noise_chunk("IV") is True
    assert is_noise_chunk("XII.") is True
    assert is_noise_chunk("***") is True
    assert is_noise_chunk("... — !!!") is True
    assert is_noise_chunk("I went home.") is False
    assert is_noise_chunk("Chapter 1 begins now.") is False

    text = "IV\n\n***\n\nThe sun rose over the harbor and the bells rang.\n\nXII\n\n---"
    chunks = chunk_text(text)
    assert chunks == ["The sun rose over the harbor and the bells rang."]


def test_router_ingests_markdown_and_rejects_unsupported_or_empty() -> None:
    md_bytes = (
        b"# First Canto\n\n"
        b"Sing in me, Muse, and through me tell the story of that man skilled in all ways.\n\n"
        b"## Second Canto\n\n"
        b"He saw the townlands and learned the minds of many distant men.\n"
    )

    chapters = ingest_document(
        filename="odyssey.md",
        content=md_bytes,
        fallback_title="The Odyssey",
    )
    assert len(chapters) == 2
    assert chapters[0].title == "First Canto"
    assert len(chapters[0].chunks) == 1
    assert chapters[1].title == "Second Canto"
    assert len(chapters[1].chunks) == 1

    with pytest.raises(UnsupportedFormatError):
        ingest_document(filename="paper.docx", content=b"PK\x03\x04", fallback_title="Paper")

    with pytest.raises(EmptyDocumentError):
        ingest_document(
            filename="empty.md",
            content=b"# Heading\n\nIV\n***\n",
            fallback_title="Empty",
        )
