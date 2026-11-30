import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { WorkerRecord } from "../api/workers";
import { WorkersPage } from "./WorkersPage";

const LOCAL_WORKER: WorkerRecord = {
  id: "worker-local-1",
  name: "Local Worker",
  base_url: "http://127.0.0.1:8880",
  is_local: true,
  status: "online",
  engine: "kokoro-onnx",
  device_type: "cpu",
  voices: [
    {
      id: "af_bella",
      name: "Bella",
      lang: "en-us",
      voice_hash: "abcdef1234567890",
      is_custom: false,
    },
    {
      id: "custom_homer",
      name: "Homer Custom",
      lang: "en-us",
      voice_hash: "9876543210fedcba",
      is_custom: true,
    },
  ],
  last_seen_at: "2026-11-30T00:00:00Z",
  created_at: "2026-11-30T00:00:00Z",
};

const REMOTE_WORKER: WorkerRecord = {
  id: "worker-remote-1",
  name: "GPU Workstation",
  base_url: "http://192.168.1.50:8880",
  is_local: false,
  status: "busy",
  engine: "kokoro-onnx",
  device_type: "cuda",
  voices: [
    {
      id: "af_bella",
      name: "Bella",
      lang: "en-us",
      voice_hash: "abcdef1234567890",
      is_custom: false,
    },
  ],
  last_seen_at: "2026-11-30T00:00:00Z",
  created_at: "2026-11-30T00:01:00Z",
};

describe("WorkersPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders workers with status/hardware badges, highlights custom voices, and disables delete on active local worker", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify([LOCAL_WORKER, REMOTE_WORKER]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );

    render(<WorkersPage />);

    await waitFor(() => {
      expect(screen.getByText("Local Worker")).toBeInTheDocument();
      expect(screen.getByText("GPU Workstation")).toBeInTheDocument();
    });

    expect(screen.getByText("Online")).toBeInTheDocument();
    expect(screen.getByText("Busy")).toBeInTheDocument();
    expect(screen.getByText("CPU")).toBeInTheDocument();
    expect(screen.getByText("CUDA")).toBeInTheDocument();
    expect(screen.getByText("Homer Custom")).toBeInTheDocument();
    expect(screen.getByText("1 Custom")).toBeInTheDocument();

    const localDeleteBtn = screen.getByRole("button", { name: "Local Active" });
    expect(localDeleteBtn).toBeDisabled();

    const remoteDeleteBtn = screen.getByRole("button", { name: "Remove" });
    expect(remoteDeleteBtn).not.toBeDisabled();
  });

  it("registers a new remote worker and allows removing it", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(REMOTE_WORKER), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        })
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    render(<WorkersPage />);

    await waitFor(() => {
      expect(screen.getByText("No Workers Registered")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByPlaceholderText("GPU Workstation"), {
      target: { value: "GPU Workstation" },
    });
    fireEvent.change(screen.getByPlaceholderText("http://192.168.1.50:8880"), {
      target: { value: "http://192.168.1.50:8880" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Register Worker" }));

    await waitFor(() => {
      expect(screen.getByText("GPU Workstation")).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/v1/workers",
      expect.objectContaining({ method: "POST" })
    );

    fireEvent.click(screen.getByRole("button", { name: "Remove" }));

    await waitFor(() => {
      expect(screen.queryByText("GPU Workstation")).not.toBeInTheDocument();
    });
  });

  it("updates worker status and hardware live when worker.updated SSE events arrive", async () => {
    const originalEventSource = globalThis.EventSource;
    const listeners = new Map<string, Set<(event: Event) => void>>();

    class StubEventSource {
      constructor(_url: string) {}
      addEventListener(type: string, listener: (event: Event) => void): void {
        const set = listeners.get(type) ?? new Set();
        set.add(listener);
        listeners.set(type, set);
      }
      close(): void {}
    }

    globalThis.EventSource = StubEventSource as unknown as typeof EventSource;

    try {
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
        new Response(JSON.stringify([LOCAL_WORKER]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );

      render(<WorkersPage />);

      await waitFor(() => {
        expect(screen.getByText("Local Worker")).toBeInTheDocument();
      });
      expect(screen.getByText("Online")).toBeInTheDocument();
      expect(screen.getByText("CPU")).toBeInTheDocument();

      act(() => {
        const event = new MessageEvent("worker.updated", {
          data: JSON.stringify({
            worker_id: LOCAL_WORKER.id,
            status: "busy",
            device_type: "cuda",
          }),
        });
        for (const cb of listeners.get("worker.updated") ?? []) {
          cb(event);
        }
      });

      await waitFor(() => {
        expect(screen.getByText("Busy")).toBeInTheDocument();
        expect(screen.getByText("CUDA")).toBeInTheDocument();
      });
    } finally {
      globalThis.EventSource = originalEventSource;
    }
  });
});
