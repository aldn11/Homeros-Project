import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { NewConversionModal } from "./NewConversionModal";

const MOCK_VOICES = [
  {
    engine: "mock",
    voice_id: "af_heart",
    name: "English US - Heart (Female)",
    lang: "en-us",
    voice_hash: "hash_123",
    is_custom: false,
    worker_ids: ["worker-1"],
    worker_count: 1,
  },
];

const MOCK_WORKERS = [
  {
    id: "worker-1",
    name: "Local Node",
    base_url: "http://127.0.0.1:8880",
    is_local: true,
    status: "online",
    engine: "mock",
    device_type: "cpu",
    voices: [],
    last_seen_at: null,
    created_at: "2026-11-30T00:00:00Z",
  },
];

describe("NewConversionModal progressive disclosure and 422 handling", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows PDF Extraction Mode only when a .pdf file is selected and submits pdf_mode", async () => {
    let capturedFormData: FormData | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/voices")) {
        return new Response(JSON.stringify(MOCK_VOICES), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/workers")) {
        return new Response(JSON.stringify(MOCK_WORKERS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs") && init?.method === "POST") {
        capturedFormData = init.body as FormData;
        return new Response(
          JSON.stringify({
            id: "job-1",
            title: "Paper",
            slug: "paper",
            category: "books",
            source_filename: "paper.pdf",
            source_format: "pdf",
            pdf_mode: "academic",
            engine: "mock",
            voice_id: "af_heart",
            voice_name: "English US - Heart (Female)",
            voice_hash: "hash_123",
            speed: 1.0,
            execution_mode: "dedicated",
            target_worker_id: null,
            status: "queued",
            error_message: null,
            total_chapters: 1,
            completed_chapters: 0,
            total_chunks: 1,
            completed_chunks: 0,
            progress_percent: 0,
            current_chapter_index: 1,
            current_chapter_percent: 0,
            active_worker_names: [],
            duration_seconds: null,
            created_at: "2026-11-30T00:00:00Z",
            updated_at: "2026-11-30T00:00:00Z",
            completed_at: null,
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response("Not Found", { status: 404 });
    });

    const onClose = vi.fn();
    const onCreated = vi.fn();

    render(<NewConversionModal isOpen={true} onClose={onClose} onCreated={onCreated} />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Start Conversion" })).not.toBeDisabled();
    });

    // Hidden initially
    expect(screen.queryByLabelText(/PDF Extraction Mode/i)).not.toBeInTheDocument();

    const fileInput = screen.getByLabelText("Source Document");

    // Selecting an .epub keeps PDF Extraction Mode hidden
    const epubFile = new File(["epub-bytes"], "odyssey.epub", { type: "application/epub+zip" });
    fireEvent.change(fileInput, { target: { files: [epubFile] } });
    expect(screen.queryByLabelText(/PDF Extraction Mode/i)).not.toBeInTheDocument();

    // Selecting a .pdf reveals PDF Extraction Mode
    const pdfFile = new File(["%PDF-1.4"], "paper.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });
    const modeSelect = screen.getByLabelText(/PDF Extraction Mode/i);
    expect(modeSelect).toBeInTheDocument();

    fireEvent.change(modeSelect, { target: { value: "academic" } });
    fireEvent.click(screen.getByRole("button", { name: "Start Conversion" }));

    await waitFor(() => {
      expect(onCreated).toHaveBeenCalledTimes(1);
    });
    expect(capturedFormData).not.toBeNull();
    expect(capturedFormData!.get("pdf_mode")).toBe("academic");
  });

  it("displays 422 scanned PDF validation error cleanly inside the modal", async () => {
    const scannedError =
      "No extractable text found. Scanned/image-only PDFs are not supported in v1.";

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/voices")) {
        return new Response(JSON.stringify(MOCK_VOICES), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/workers")) {
        return new Response(JSON.stringify(MOCK_WORKERS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs") && init?.method === "POST") {
        return new Response(JSON.stringify({ detail: scannedError }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("Not Found", { status: 404 });
    });

    const onClose = vi.fn();
    const onCreated = vi.fn();

    render(<NewConversionModal isOpen={true} onClose={onClose} onCreated={onCreated} />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Start Conversion" })).not.toBeDisabled();
    });

    const fileInput = screen.getByLabelText("Source Document");
    const pdfFile = new File(["%PDF-1.4"], "scanned.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    fireEvent.click(screen.getByRole("button", { name: "Start Conversion" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(scannedError);
    });
    expect(onCreated).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
