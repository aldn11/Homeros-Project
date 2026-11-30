import { type FormEvent, useCallback, useEffect, useState } from "react";

import { useHubEvents, type WorkerUpdatedEvent } from "../api/events";
import {
  deleteWorker,
  fetchWorkers,
  registerWorker,
  type WorkerRecord,
} from "../api/workers";

const WORKERS_POLL_INTERVAL_MS = 10_000;

function formatHardwareLabel(deviceType: string): string {
  switch (deviceType.toLowerCase()) {
    case "cuda":
      return "CUDA";
    case "rocm":
      return "ROCm";
    case "coreml":
      return "CoreML";
    case "cpu":
      return "CPU";
    default:
      return "Unknown";
  }
}

function getStatusMeta(status: string): { label: string; badgeClass: string; dotClass: string } {
  if (status === "online") {
    return {
      label: "Online",
      badgeClass: "border-cypress/40 bg-parchment text-cypress",
      dotClass: "bg-cypress",
    };
  }
  if (status === "busy") {
    return {
      label: "Busy",
      badgeClass: "border-amber-gold/40 bg-parchment text-amber-gold",
      dotClass: "bg-amber-gold animate-pulse",
    };
  }
  return {
    label: "Offline",
    badgeClass: "border-crimson-clay/40 bg-parchment text-crimson-clay",
    dotClass: "bg-crimson-clay",
  };
}

function isProtectedLocalWorker(worker: WorkerRecord): boolean {
  return worker.is_local && (worker.status === "online" || worker.status === "busy");
}

export function WorkersPage() {
  const [workers, setWorkers] = useState<WorkerRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const loadWorkers = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await fetchWorkers(signal);
      setWorkers(data);
      setError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load workers.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadWorkers(controller.signal);

    const timer = window.setInterval(() => {
      void loadWorkers();
    }, WORKERS_POLL_INTERVAL_MS);

    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [loadWorkers]);

  const handleWorkerUpdated = useCallback((event: WorkerUpdatedEvent) => {
    setWorkers((prev) =>
      prev.map((worker) =>
        worker.id === event.worker_id
          ? {
              ...worker,
              status: event.status,
              device_type: event.device_type,
            }
          : worker
      )
    );
  }, []);

  useHubEvents({
    onWorkerUpdated: handleWorkerUpdated,
    onOpen: (needsResync) => {
      if (needsResync) {
        void loadWorkers();
      }
    },
  });

  const handleRegister = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedName = name.trim();
    const trimmedUrl = baseUrl.trim();
    if (!trimmedName || !trimmedUrl) {
      setFormError("Please enter both a worker name and a valid base URL.");
      return;
    }

    setSubmitting(true);
    setFormError(null);
    try {
      const created = await registerWorker({ name: trimmedName, base_url: trimmedUrl });
      setWorkers((prev) => [...prev, created]);
      setName("");
      setBaseUrl("");
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to register worker.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (worker: WorkerRecord) => {
    if (isProtectedLocalWorker(worker)) {
      return;
    }
    setDeletingId(worker.id);
    setError(null);
    try {
      await deleteWorker(worker.id);
      setWorkers((prev) => prev.filter((item) => item.id !== worker.id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove worker.");
    } finally {
      setDeletingId(null);
    }
  };

  const onlineCount = workers.filter((w) => w.status === "online" || w.status === "busy").length;
  const customVoiceTotal = workers.reduce(
    (sum, worker) => sum + worker.voices.filter((v) => v.is_custom).length,
    0
  );

  return (
    <section className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-sand-border pb-5">
        <div className="space-y-1.5">
          <h1 className="font-serif text-4xl font-bold tracking-tight text-ink">Workers</h1>
          <p className="text-sm text-ink-muted">
            Monitor local and remote synthesis nodes, hardware acceleration, and synced voicepacks.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="border border-sand-border bg-parchment-elevated px-3.5 py-2 font-mono text-xs text-ink">
            <span className="text-ink-muted">Active Nodes: </span>
            <span className="font-semibold">
              {onlineCount}/{workers.length}
            </span>
          </div>
          <div className="border border-sand-border bg-parchment-elevated px-3.5 py-2 font-mono text-xs text-ink">
            <span className="text-ink-muted">Custom Voicepacks: </span>
            <span className="font-semibold text-terracotta">{customVoiceTotal}</span>
          </div>
          <button
            type="button"
            onClick={() => void loadWorkers()}
            className="border border-sand-border bg-parchment-elevated px-3.5 py-2 text-xs font-medium text-ink transition hover:border-ink hover:bg-parchment"
          >
            Refresh
          </button>
        </div>
      </div>

      <div className="border border-sand-border bg-parchment-elevated p-6 shadow-editorial-sm">
        <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-serif text-2xl font-semibold text-ink">Register Remote Worker</h2>
          <span className="font-mono text-xs text-ink-muted">
            Probes GET /health immediately on registration
          </span>
        </div>

        <form onSubmit={handleRegister} className="grid gap-4 md:grid-cols-[1fr_1.4fr_auto]">
          <label className="space-y-1.5 text-xs font-medium uppercase tracking-wider text-ink-muted">
            <span>Worker Name</span>
            <input
              type="text"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="GPU Workstation"
              className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink placeholder:text-ink-muted/60 focus:border-terracotta focus:outline-none"
            />
          </label>

          <label className="space-y-1.5 text-xs font-medium uppercase tracking-wider text-ink-muted">
            <span>Base URL</span>
            <input
              type="url"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="http://192.168.1.50:8880"
              className="w-full border border-sand-border bg-parchment px-3 py-2 font-mono text-sm font-normal normal-case tracking-normal text-ink placeholder:text-ink-muted/60 focus:border-terracotta focus:outline-none"
            />
          </label>

          <div className="flex items-end">
            <button
              type="submit"
              disabled={submitting}
              className="w-full border border-ink bg-terracotta px-5 py-2 text-sm font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark disabled:cursor-not-allowed disabled:opacity-60 md:w-auto"
            >
              {submitting ? "Probing..." : "Register Worker"}
            </button>
          </div>
        </form>

        {formError && (
          <p
            role="alert"
            className="mt-3 border border-crimson-clay/40 bg-parchment px-3 py-2 text-xs font-medium text-crimson-clay"
          >
            {formError}
          </p>
        )}
      </div>

      {error && (
        <div
          role="alert"
          className="border border-crimson-clay/40 bg-parchment-elevated px-4 py-3 text-sm text-crimson-clay"
        >
          {error}
        </div>
      )}

      {loading ? (
        <div className="border border-sand-border bg-parchment-elevated p-8 text-center font-mono text-xs text-ink-muted">
          Loading registered workers...
        </div>
      ) : workers.length === 0 ? (
        <div className="border border-sand-border bg-parchment-elevated bg-halftone-subtle p-10 text-center">
          <h2 className="font-serif text-2xl font-semibold text-ink">No Workers Registered</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-ink-muted">
            Start the local worker on Hub boot or register a remote TTS worker above to begin
            synthesizing audiobooks.
          </p>
        </div>
      ) : (
        <div className="grid gap-5 md:grid-cols-2">
          {workers.map((worker) => {
            const statusMeta = getStatusMeta(worker.status);
            const customVoices = worker.voices.filter((voice) => voice.is_custom);
            const protectedLocal = isProtectedLocalWorker(worker);

            return (
              <article
                key={worker.id}
                className="flex flex-col justify-between border border-sand-border bg-parchment-elevated p-5 shadow-editorial-sm"
              >
                <div className="space-y-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="font-serif text-2xl font-bold leading-snug text-ink">
                          {worker.name}
                        </h3>
                        {worker.is_local && (
                          <span className="border border-terracotta/40 bg-ochre-light/30 px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-wide text-ink">
                            Local
                          </span>
                        )}
                      </div>
                      <p className="mt-0.5 truncate font-mono text-xs text-ink-muted">
                        {worker.base_url}
                      </p>
                    </div>

                    <span
                      className={`inline-flex shrink-0 items-center gap-1.5 border px-2.5 py-1 font-mono text-xs font-medium ${statusMeta.badgeClass}`}
                    >
                      <span className={`h-2 w-2 rounded-full ${statusMeta.dotClass}`} />
                      {statusMeta.label}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
                    <span className="border border-sand-border bg-parchment px-2.5 py-1 text-ink">
                      HW: <strong className="font-semibold">{formatHardwareLabel(worker.device_type)}</strong>
                    </span>
                    <span className="border border-sand-border bg-parchment px-2.5 py-1 text-ink">
                      Engine:{" "}
                      <strong className="font-semibold">{worker.engine ?? "Unprobed"}</strong>
                    </span>
                    <span className="border border-sand-border bg-parchment px-2.5 py-1 text-ink">
                      Voices: <strong className="font-semibold">{worker.voices.length}</strong>
                    </span>
                    {customVoices.length > 0 && (
                      <span className="border border-terracotta/50 bg-ochre-light/40 px-2.5 py-1 font-semibold text-ink">
                        {customVoices.length} Custom
                      </span>
                    )}
                  </div>

                  <div className="border-t border-sand-border pt-3">
                    <div className="mb-2 flex items-center justify-between">
                      <span className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                        Voice Inventory
                      </span>
                      <span className="font-mono text-[11px] text-ink-muted">
                        {worker.voices.length === 0
                          ? "No voices synced"
                          : `${worker.voices.length} available`}
                      </span>
                    </div>

                    {worker.voices.length > 0 && (
                      <ul className="max-h-44 space-y-1.5 overflow-y-auto pr-1">
                        {worker.voices.map((voice) => (
                          <li
                            key={`${voice.id}-${voice.voice_hash}`}
                            className={`flex items-center justify-between gap-2 border px-2.5 py-1.5 text-xs ${
                              voice.is_custom
                                ? "border-terracotta/50 bg-ochre-light/25"
                                : "border-sand-border bg-parchment"
                            }`}
                          >
                            <div className="flex min-w-0 items-center gap-2">
                              <span className="truncate font-medium text-ink">{voice.name}</span>
                              <span className="font-mono text-[11px] text-ink-muted">
                                {voice.lang}
                              </span>
                              {voice.is_custom && (
                                <span className="border border-terracotta bg-terracotta px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wide text-parchment">
                                  Custom
                                </span>
                              )}
                            </div>
                            <span
                              title={voice.voice_hash}
                              className="shrink-0 font-mono text-[11px] text-ink-muted"
                            >
                              {voice.voice_hash.slice(0, 8)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                <div className="mt-5 flex items-center justify-between border-t border-sand-border pt-3">
                  <span className="font-mono text-[11px] text-ink-muted">
                    {worker.last_seen_at
                      ? `Seen ${new Date(worker.last_seen_at).toLocaleTimeString()}`
                      : "Never reached"}
                  </span>

                  <button
                    type="button"
                    disabled={protectedLocal || deletingId === worker.id}
                    title={
                      protectedLocal
                        ? "Active local worker cannot be removed while running"
                        : "Remove worker"
                    }
                    onClick={() => void handleDelete(worker)}
                    className={`border px-3 py-1.5 text-xs font-semibold transition ${
                      protectedLocal
                        ? "cursor-not-allowed border-sand-border bg-parchment text-ink-muted/60"
                        : "border-crimson-clay/50 bg-parchment text-crimson-clay hover:bg-crimson-clay hover:text-parchment"
                    }`}
                  >
                    {deletingId === worker.id
                      ? "Removing..."
                      : protectedLocal
                        ? "Local Active"
                        : "Remove"}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
