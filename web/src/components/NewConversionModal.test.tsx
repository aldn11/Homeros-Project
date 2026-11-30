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

  it("toggles Dedicated vs Distributed execution mode, shows matching worker count, and hides worker dropdown in Distributed mode", async () => {
    let capturedFormData: FormData | null = null;

    const multiVoices = [
      {
        engine: "mock",
        voice_id: "af_heart",
        name: "English US - Heart (Female)",
        lang: "en-us",
        voice_hash: "hash_shared_abc123",
        is_custom: false,
        worker_ids: ["worker-1", "worker-2", "worker-offline"],
        worker_count: 2,
      },
      {
        engine: "mock",
        voice_id: "custom_narrator",
        name: "Custom Narrator",
        lang: "en-us",
        voice_hash: "hash_custom_xyz999",
        is_custom: true,
        worker_ids: ["worker-2"],
        worker_count: 1,
      },
    ];

    const multiWorkers = [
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
      {
        id: "worker-2",
        name: "GPU Node",
        base_url: "http://192.168.1.50:8880",
        is_local: false,
        status: "online",
        engine: "mock",
        device_type: "cuda",
        voices: [],
        last_seen_at: null,
        created_at: "2026-11-30T00:00:01Z",
      },
      {
        id: "worker-offline",
        name: "Offline Node",
        base_url: "http://192.168.1.99:8880",
        is_local: false,
        status: "offline",
        engine: "mock",
        device_type: "cpu",
        voices: [],
        last_seen_at: null,
        created_at: "2026-11-30T00:00:02Z",
      },
    ];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/voices")) {
        return new Response(JSON.stringify(multiVoices), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/workers")) {
        return new Response(JSON.stringify(multiWorkers), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/jobs") && init?.method === "POST") {
        capturedFormData = init.body as FormData;
        return new Response(
          JSON.stringify({
            id: "job-dist-1",
            title: "Iliad",
            slug: "iliad",
            category: "books",
            source_filename: "iliad.md",
            source_format: "md",
            pdf_mode: null,
            engine: "mock",
            voice_id: "af_heart",
            voice_name: "English US - Heart (Female)",
            voice_hash: "hash_shared_abc123",
            speed: 1.0,
            execution_mode: "distributed",
            target_worker_id: null,
            status: "queued",
            error_message: null,
            total_chapters: 1,
            completed_chapters: 0,
            total_chunks: 4,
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

    // Dedicated mode is active by default; worker dropdown is visible
    const dedicatedRadio = screen.getByRole("radio", { name: /Dedicated \(1 Worker\)/i });
    const distributedRadio = screen.getByRole("radio", { name: /Distributed \(Multi-Worker\)/i });
    expect(dedicatedRadio).toHaveAttribute("aria-checked", "true");
    expect(distributedRadio).toHaveAttribute("aria-checked", "false");
    expect(distributedRadio).toHaveTextContent("2 eligible online workers matching voice hash");

    const workerSelect = screen.getByLabelText(/Dedicated Worker/i);
    expect(workerSelect).toBeInTheDocument();
    fireEvent.change(workerSelect, { target: { value: "worker-2" } });

    // Switching to Distributed hides the specific-worker dropdown
    fireEvent.click(distributedRadio);
    expect(distributedRadio).toHaveAttribute("aria-checked", "true");
    expect(screen.queryByLabelText(/Dedicated Worker/i)).not.toBeInTheDocument();

    // Switching voice updates eligible worker count dynamically (1 worker matches custom hash)
    const voiceSelect = screen.getByLabelText(/Narrator Voice/i);
    fireEvent.change(voiceSelect, {
      target: { value: "mock::custom_narrator::hash_custom_xyz999" },
    });
    expect(distributedRadio).toHaveTextContent("1 eligible online worker matching voice hash");

    // Switch back to shared voice and submit in Distributed mode
    fireEvent.change(voiceSelect, {
      target: { value: "mock::af_heart::hash_shared_abc123" },
    });
    const fileInput = screen.getByLabelText("Source Document");
    const mdFile = new File(["# Book 1\n\nSing, O goddess."], "iliad.md", {
      type: "text/markdown",
    });
    fireEvent.change(fileInput, { target: { files: [mdFile] } });

    fireEvent.click(screen.getByRole("button", { name: "Start Conversion" }));

    await waitFor(() => {
      expect(onCreated).toHaveBeenCalledTimes(1);
    });
    expect(capturedFormData).not.toBeNull();
    expect(capturedFormData!.get("execution_mode")).toBe("distributed");
    expect(capturedFormData!.get("target_worker_id")).toBeNull();
  });
});
