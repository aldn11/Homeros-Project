import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { JobRecord } from "../api/jobs";
import { ActiveQueuePage } from "./ActiveQueuePage";

class MockEventSource {
  static instances: MockEventSource[] = [];

  url: string;
  closed = false;
  private listeners = new Map<string, Set<(event: Event) => void>>();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (event: Event) => void): void {
    const existing = this.listeners.get(type) ?? new Set();
    existing.add(listener);
    this.listeners.set(type, existing);
  }

  removeEventListener(type: string, listener: (event: Event) => void): void {
    this.listeners.get(type)?.delete(listener);
  }

  emit(type: string, payload?: unknown): void {
    const callbacks = this.listeners.get(type);
    if (!callbacks) {
      return;
    }
    const event =
      payload === undefined
        ? new Event(type)
        : new MessageEvent(type, { data: JSON.stringify(payload) });
    for (const cb of callbacks) {
      cb(event);
    }
  }

  close(): void {
    this.closed = true;
  }
}

function makeJob(overrides: Partial<JobRecord> = {}): JobRecord {
  return {
    id: "job-1",
    title: "The Odyssey",
    slug: "the-odyssey",
    category: "books",
    source_filename: "odyssey.md",
    source_format: "md",
    pdf_mode: null,
    engine: "mock",
    voice_id: "af_heart",
    voice_name: "English US - Heart (Female)",
    voice_hash: "hash-heart-1",
    speed: 1.0,
    execution_mode: "distributed",
    target_worker_id: null,
    status: "processing",
    error_message: null,
    total_chapters: 2,
    completed_chapters: 0,
    total_chunks: 4,
    completed_chunks: 1,
    progress_percent: 25,
    current_chapter_index: 1,
    current_chapter_percent: 50,
    active_worker_names: ["Local Worker"],
    duration_seconds: null,
    created_at: "2026-11-30T01:00:00Z",
    updated_at: "2026-11-30T01:00:10Z",
    completed_at: null,
    ...overrides,
  };
}

describe("ActiveQueuePage", () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    MockEventSource.instances = [];
    globalThis.EventSource = MockEventSource as unknown as typeof EventSource;
  });

  afterEach(() => {
    globalThis.EventSource = originalEventSource;
    vi.restoreAllMocks();
  });

  it("streams live SSE progress updates without extra refetches and shows WAV download trigger on completion", async () => {
    const activeJob = makeJob();
    const olderCompletedJob = makeJob({
      id: "job-old",
      title: "Archived Essay",
      status: "completed",
      progress_percent: 100,
      completed_chunks: 4,
      completed_chapters: 2,
      current_chapter_index: 2,
      current_chapter_percent: 100,
      active_worker_names: [],
      duration_seconds: 18.2,
    });

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify([activeJob, olderCompletedJob]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );

    render(<ActiveQueuePage />);

    await waitFor(() => {
      expect(screen.getByText("The Odyssey")).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    // Historical completed jobs should not clutter Active Queue
    expect(screen.queryByText("Archived Essay")).not.toBeInTheDocument();

    // Displays metadata badges, dual progress bars, and active worker
    expect(screen.getByText("books")).toBeInTheDocument();
    expect(screen.getByText("English US - Heart (Female)")).toBeInTheDocument();
    expect(screen.getByText("Distributed")).toBeInTheDocument();
    expect(screen.getByText("Local Worker")).toBeInTheDocument();
    expect(screen.getByText("25%")).toBeInTheDocument();
    expect(screen.getByText("50%")).toBeInTheDocument();

    expect(MockEventSource.instances).toHaveLength(1);
    const sse = MockEventSource.instances[0];

    act(() => {
      sse.emit("open");
      sse.emit("job.progress", {
        job_id: "job-1",
        status: "processing",
        completed_chunks: 3,
        total_chunks: 4,
        completed_chapters: 1,
        total_chapters: 2,
        progress_percent: 75,
        current_chapter_index: 2,
        current_chapter_percent: 50,
        active_workers: ["Local Worker", "GPU Rig"],
      });
    });

    await waitFor(() => {
      expect(screen.getByText("75%")).toBeInTheDocument();
    });
    expect(screen.getByText("GPU Rig")).toBeInTheDocument();
    expect(screen.getByText("Chapter 2")).toBeInTheDocument();
    // Updating an already-known job via SSE must not trigger an extra GET /api/v1/jobs fetch
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    act(() => {
      sse.emit("job.completed", {
        job_id: "job-1",
        status: "completed",
        completed_chunks: 4,
        total_chunks: 4,
        completed_chapters: 2,
        total_chapters: 2,
        progress_percent: 100,
        current_chapter_index: 2,
        current_chapter_percent: 100,
        active_workers: [],
        duration_seconds: 14.5,
      });
    });

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Download/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /Download/i }));
    expect(screen.getByRole("menuitem", { name: /\.mp3/i })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /\.m4b \(Chapters\)/i })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /\.wav/i })).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it("resyncs jobs when recovering from an initial SSE connection failure", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const initialJob = makeJob({ id: "job-1", progress_percent: 10 });
      const resyncedJob = makeJob({ id: "job-1", progress_percent: 80, completed_chunks: 3 });

      const fetchSpy = vi
        .spyOn(globalThis, "fetch")
        .mockResolvedValueOnce(
          new Response(JSON.stringify([initialJob]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        )
        .mockResolvedValueOnce(
          new Response(JSON.stringify([resyncedJob]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );

      render(<ActiveQueuePage />);

      await waitFor(() => {
        expect(screen.getByText("10%")).toBeInTheDocument();
      });
      expect(fetchSpy).toHaveBeenCalledTimes(1);
      expect(MockEventSource.instances).toHaveLength(1);

      // Initial connection fails before ever opening
      act(() => {
        MockEventSource.instances[0].emit("error");
      });
      expect(MockEventSource.instances[0].closed).toBe(true);
      expect(screen.getByText("Reconnecting")).toBeInTheDocument();

      // Advance past initial 1s backoff to open the retried EventSource
      act(() => {
        vi.advanceTimersByTime(1_000);
      });
      expect(MockEventSource.instances).toHaveLength(2);

      // Retried connection opens -> must trigger resync fetchJobs()
      act(() => {
        MockEventSource.instances[1].emit("open");
      });

      await waitFor(() => {
        expect(fetchSpy).toHaveBeenCalledTimes(2);
        expect(screen.getByText("80%")).toBeInTheDocument();
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it("supports Cancel and Retry actions on queued/processing and failed jobs", async () => {
    const processingJob = makeJob({
      id: "job-proc",
      title: "Live Draft",
      execution_mode: "dedicated",
      status: "processing",
    });
    const failedJob = makeJob({
      id: "job-fail",
      title: "Broken Manuscript",
      status: "failed",
      error_message: "Worker synthesis timed out after 3 attempts.",
      active_worker_names: [],
    });

    const cancelledResponse = makeJob({
      ...processingJob,
      status: "cancelled",
      active_worker_names: [],
    });
    const retriedResponse = makeJob({
      ...failedJob,
      status: "queued",
      error_message: null,
      active_worker_names: [],
    });

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/jobs" && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify([processingJob, failedJob]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/v1/jobs/job-proc/cancel" && init?.method === "POST") {
        return new Response(JSON.stringify(cancelledResponse), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/v1/jobs/job-fail/retry" && init?.method === "POST") {
        return new Response(JSON.stringify(retriedResponse), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("Not Found", { status: 404 });
    });

    render(<ActiveQueuePage />);

    await waitFor(() => {
      expect(screen.getByText("Live Draft")).toBeInTheDocument();
      expect(screen.getByText("Broken Manuscript")).toBeInTheDocument();
    });

    expect(screen.getByText("Dedicated")).toBeInTheDocument();
    expect(screen.getByText("Worker synthesis timed out after 3 attempts.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/v1/jobs/job-proc/cancel",
        expect.objectContaining({ method: "POST" })
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Cancelled")).toBeInTheDocument();
    });

    const retryButtons = screen.getAllByRole("button", { name: "Retry" });
    // Click Retry on Broken Manuscript (the second card)
    fireEvent.click(retryButtons[retryButtons.length - 1]);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/v1/jobs/job-fail/retry",
        expect.objectContaining({ method: "POST" })
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Queued")).toBeInTheDocument();
    });
  });
});
