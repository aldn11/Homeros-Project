import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { JobRecord } from "../api/jobs";
import { LibraryPage } from "./LibraryPage";

function makeJob(overrides: Partial<JobRecord> = {}): JobRecord {
  return {
    id: "job-1",
    title: "The Iliad",
    slug: "the-iliad",
    category: "books",
    source_filename: "iliad.md",
    source_format: "md",
    pdf_mode: null,
    engine: "mock",
    voice_id: "af_heart",
    voice_name: "English US - Heart (Female)",
    voice_hash: "hash-heart-1",
    speed: 1.0,
    execution_mode: "dedicated",
    target_worker_id: "w-1",
    status: "completed",
    error_message: null,
    total_chapters: 2,
    completed_chapters: 2,
    total_chunks: 4,
    completed_chunks: 4,
    progress_percent: 100,
    current_chapter_index: 2,
    current_chapter_percent: 100,
    active_worker_names: [],
    duration_seconds: 124,
    created_at: "2026-11-30T01:00:00Z",
    updated_at: "2026-11-30T01:01:00Z",
    completed_at: "2026-11-30T01:01:00Z",
    ...overrides,
  };
}

describe("LibraryPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("filters completed items by default and custom categories", async () => {
    const bookJob = makeJob({
      id: "job-book",
      title: "The Iliad",
      category: "books",
      source_format: "epub",
    });
    const articleJob = makeJob({
      id: "job-article",
      title: "Distributed Systems Essay",
      slug: "distributed-systems-essay",
      category: "articles",
      source_format: "pdf",
      voice_name: "English US - Michael (Male)",
      duration_seconds: 75,
    });
    const customJob = makeJob({
      id: "job-custom",
      title: "Attention Paper",
      slug: "attention-paper",
      category: "research-papers",
      source_format: "pdf",
    });
    const queuedJob = makeJob({
      id: "job-queued",
      title: "Still Synthesizing",
      status: "processing",
      category: "books",
    });

    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify([bookJob, articleJob, customJob, queuedJob]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );

    render(<LibraryPage />);

    await waitFor(() => {
      expect(screen.getByText("The Iliad")).toBeInTheDocument();
    });

    // Only completed jobs are shown in Library
    expect(screen.queryByText("Still Synthesizing")).not.toBeInTheDocument();
    expect(screen.getByText("Distributed Systems Essay")).toBeInTheDocument();
    expect(screen.getByText("Attention Paper")).toBeInTheDocument();

    // Default tabs + custom category tab
    expect(screen.getByRole("tab", { name: /All/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Books/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Articles/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Scripts/i })).toBeInTheDocument();
    const customTab = screen.getByRole("tab", { name: /Research Papers/i });
    expect(customTab).toBeInTheDocument();

    // Filter to Articles
    fireEvent.click(screen.getByRole("tab", { name: /Articles/i }));
    expect(screen.getByText("Distributed Systems Essay")).toBeInTheDocument();
    expect(screen.queryByText("The Iliad")).not.toBeInTheDocument();
    expect(screen.queryByText("Attention Paper")).not.toBeInTheDocument();

    // Filter to custom category
    fireEvent.click(customTab);
    expect(screen.getByText("Attention Paper")).toBeInTheDocument();
    expect(screen.queryByText("Distributed Systems Essay")).not.toBeInTheDocument();

    // Empty category shows Show All recovery
    fireEvent.click(screen.getByRole("tab", { name: /Scripts/i }));
    expect(screen.getByText("No Completed Items in Scripts")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show All" }));
    expect(screen.getByText("The Iliad")).toBeInTheDocument();
  });

  it("supports multi-format download picker with transcoding loading state and repeat downloads", async () => {
    const job = makeJob();

    let resolveM4b!: (res: Response) => void;
    const m4bPromise = new Promise<Response>((resolve) => {
      resolveM4b = resolve;
    });

    const originalCreateObjectUrl = URL.createObjectURL;
    const originalRevokeObjectUrl = URL.revokeObjectURL;
    const createObjectUrlSpy = vi.fn().mockReturnValue("blob:homeros-test-export");
    const revokeObjectUrlSpy = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: createObjectUrlSpy,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: revokeObjectUrlSpy,
    });
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    try {
      const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/v1/jobs") {
          return new Response(JSON.stringify([job]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url === "/api/v1/jobs/job-1/export?format=m4b") {
          return m4bPromise;
        }
        if (url === "/api/v1/jobs/job-1/export?format=mp3") {
          return new Response(new Uint8Array([1, 2, 3]), {
            status: 200,
            headers: {
              "Content-Type": "audio/mpeg",
              "Content-Disposition": 'attachment; filename="the-iliad.mp3"',
            },
          });
        }
        return new Response("Not Found", { status: 404 });
      });

      render(<LibraryPage />);

      await waitFor(() => {
        expect(screen.getByText("The Iliad")).toBeInTheDocument();
      });

      // Open format picker and select .m4b (Chapters)
      fireEvent.click(screen.getByRole("button", { name: /Download/i }));
      expect(screen.getByRole("menuitem", { name: /\.mp3/i })).toBeInTheDocument();
      expect(screen.getByRole("menuitem", { name: /\.m4b \(Chapters\)/i })).toBeInTheDocument();
      expect(screen.getByRole("menuitem", { name: /\.wav/i })).toBeInTheDocument();

      fireEvent.click(screen.getByRole("menuitem", { name: /\.m4b \(Chapters\)/i }));

      // Shows loading/transcoding indicator while ffmpeg request is in flight
      await waitFor(() => {
        expect(screen.getByRole("button", { name: /Transcoding \.m4b/i })).toBeDisabled();
      });

      resolveM4b(
        new Response(new Uint8Array([4, 5, 6]), {
          status: 200,
          headers: {
            "Content-Type": "audio/mp4",
            "Content-Disposition": 'attachment; filename="the-iliad.m4b"',
          },
        })
      );

      await waitFor(() => {
        expect(screen.getByRole("button", { name: /Download/i })).not.toBeDisabled();
      });
      expect(createObjectUrlSpy).toHaveBeenCalledTimes(1);
      expect(revokeObjectUrlSpy).toHaveBeenCalledTimes(1);
      expect(clickSpy).toHaveBeenCalledTimes(1);

      // Repeat download in another format (.mp3)
      fireEvent.click(screen.getByRole("button", { name: /Download/i }));
      fireEvent.click(screen.getByRole("menuitem", { name: /\.mp3/i }));

      await waitFor(() => {
        expect(fetchSpy).toHaveBeenCalledWith("/api/v1/jobs/job-1/export?format=mp3");
      });
      await waitFor(() => {
        expect(clickSpy).toHaveBeenCalledTimes(2);
      });
    } finally {
      Object.defineProperty(URL, "createObjectURL", {
        configurable: true,
        writable: true,
        value: originalCreateObjectUrl,
      });
      Object.defineProperty(URL, "revokeObjectURL", {
        configurable: true,
        writable: true,
        value: originalRevokeObjectUrl,
      });
    }
  });

  it("requires confirmation before deleting a library item and removes it on confirm", async () => {
    const job = makeJob({ id: "job-del", title: "Obsolete Draft" });

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/jobs" && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify([job]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/v1/jobs/job-del" && init?.method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return new Response("Not Found", { status: 404 });
    });

    render(<LibraryPage />);

    await waitFor(() => {
      expect(screen.getByText("Obsolete Draft")).toBeInTheDocument();
    });

    // Click Delete -> shows confirmation, does NOT call DELETE yet
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByRole("button", { name: "Confirm Delete" })).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalledWith(
      "/api/v1/jobs/job-del",
      expect.objectContaining({ method: "DELETE" })
    );

    // Cancel keeps item intact
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByText("Obsolete Draft")).toBeInTheDocument();

    // Confirm sends DELETE and removes item
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Delete" }));

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/v1/jobs/job-del",
        expect.objectContaining({ method: "DELETE" })
      );
    });
    await waitFor(() => {
      expect(screen.queryByText("Obsolete Draft")).not.toBeInTheDocument();
    });
  });

  it("creates a new conversion via New Conversion modal and displays queued notice", async () => {
    const existingJob = makeJob();
    const createdJob = makeJob({
      id: "job-2",
      title: "Odyssey Notes",
      slug: "odyssey-notes",
      status: "queued",
      completed_chapters: 0,
      completed_chunks: 0,
      progress_percent: 0,
      duration_seconds: null,
      completed_at: null,
    });

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/jobs" && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify([existingJob]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/v1/voices") {
        return new Response(
          JSON.stringify([
            {
              engine: "mock",
              voice_id: "af_heart",
              name: "English US - Heart (Female)",
              lang: "en-us",
              voice_hash: "hash-heart-1",
              is_custom: false,
              worker_ids: ["w-1"],
              worker_count: 1,
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url === "/api/v1/workers") {
        return new Response(
          JSON.stringify([
            {
              id: "w-1",
              name: "Local Worker",
              base_url: "http://127.0.0.1:8880",
              is_local: true,
              status: "online",
              engine: "mock",
              device_type: "cpu",
              voices: [],
              last_seen_at: "2026-11-30T01:00:00Z",
              created_at: "2026-11-30T01:00:00Z",
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url === "/api/v1/jobs" && init?.method === "POST") {
        return new Response(JSON.stringify(createdJob), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("Not Found", { status: 404 });
    });

    render(<LibraryPage />);

    await waitFor(() => {
      expect(screen.getByText("The Iliad")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "New Conversion" }));

    await waitFor(() => {
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByRole("option", { name: /Local Worker/i })).toBeInTheDocument();
    });

    const fileInput = screen.getByLabelText("Source Document");
    const mdFile = new File(["# Chapter 1\n\nHello world."], "odyssey.md", {
      type: "text/markdown",
    });
    fireEvent.change(fileInput, { target: { files: [mdFile] } });

    fireEvent.change(screen.getByPlaceholderText("Defaults to filename"), {
      target: { value: "Odyssey Notes" },
    });
    fireEvent.change(screen.getByLabelText(/Dedicated Worker/i), {
      target: { value: "w-1" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Start Conversion" }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/Queued "Odyssey Notes"/i);
    });
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/v1/jobs",
      expect.objectContaining({ method: "POST" })
    );
  });
});
