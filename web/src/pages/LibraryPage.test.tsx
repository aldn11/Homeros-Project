import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LibraryPage } from "./LibraryPage";

describe("LibraryPage and NewConversionModal", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders completed jobs with WAV download link and creates a new conversion via modal", async () => {
    const existingJob = {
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
      duration_seconds: 12.4,
      created_at: "2026-11-30T01:00:00Z",
      updated_at: "2026-11-30T01:01:00Z",
      completed_at: "2026-11-30T01:01:00Z",
    };

    const createdJob = {
      ...existingJob,
      id: "job-2",
      title: "Odyssey Notes",
      slug: "odyssey-notes",
      status: "queued",
      completed_chapters: 0,
      completed_chunks: 0,
      progress_percent: 0,
      duration_seconds: null,
      completed_at: null,
    };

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

    const downloadLink = screen.getByRole("link", { name: "Download .WAV" });
    expect(downloadLink).toHaveAttribute("href", "/api/v1/jobs/job-1/export?format=wav");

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
      expect(screen.getByText("Odyssey Notes")).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/v1/jobs",
      expect.objectContaining({ method: "POST" })
    );
  });
});
