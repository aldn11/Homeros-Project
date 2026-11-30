import { useCallback, useEffect, useState } from "react";

import { fetchJobs, getWavExportUrl, type JobRecord } from "../api/jobs";
import { NewConversionModal } from "../components/NewConversionModal";

const ACTIVE_POLL_INTERVAL_MS = 2_500;

function formatDuration(seconds: number | null): string {
  if (seconds === null || Number.isNaN(seconds)) {
    return "—";
  }
  const rounded = Math.max(0, Math.round(seconds));
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

function getJobStatusMeta(status: string): { label: string; badgeClass: string; dotClass: string } {
  switch (status) {
    case "completed":
      return {
        label: "Completed",
        badgeClass: "border-cypress/40 bg-parchment text-cypress",
        dotClass: "bg-cypress",
      };
    case "processing":
      return {
        label: "Processing",
        badgeClass: "border-amber-gold/40 bg-parchment text-amber-gold",
        dotClass: "bg-amber-gold animate-pulse",
      };
    case "assembling":
      return {
        label: "Assembling",
        badgeClass: "border-amber-gold/40 bg-parchment text-amber-gold",
        dotClass: "bg-amber-gold animate-pulse",
      };
    case "queued":
      return {
        label: "Queued",
        badgeClass: "border-sand-border bg-parchment text-ink-muted",
        dotClass: "bg-ink-muted",
      };
    case "failed":
      return {
        label: "Failed",
        badgeClass: "border-crimson-clay/40 bg-parchment text-crimson-clay",
        dotClass: "bg-crimson-clay",
      };
    default:
      return {
        label: status,
        badgeClass: "border-sand-border bg-parchment text-ink-muted",
        dotClass: "bg-ink-muted",
      };
  }
}

export function LibraryPage() {
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);

  const loadJobs = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await fetchJobs(signal);
      setJobs(data);
      setError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load library.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadJobs(controller.signal);
    return () => {
      controller.abort();
    };
  }, [loadJobs]);

  const hasActiveJobs = jobs.some((job) =>
    ["queued", "processing", "assembling"].includes(job.status)
  );

  useEffect(() => {
    if (!hasActiveJobs) {
      return;
    }
    const timer = window.setInterval(() => {
      void loadJobs();
    }, ACTIVE_POLL_INTERVAL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [hasActiveJobs, loadJobs]);

  const completedCount = jobs.filter((job) => job.status === "completed").length;

  return (
    <section className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-sand-border pb-5">
        <div className="space-y-1.5">
          <h1 className="font-serif text-4xl font-bold tracking-tight text-ink">Library</h1>
          <p className="text-sm text-ink-muted">
            Convert Markdown and plain text documents into lossless FLAC masters and download WAV
            audio.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="border border-sand-border bg-parchment-elevated px-3.5 py-2 font-mono text-xs text-ink">
            <span className="text-ink-muted">Completed: </span>
            <span className="font-semibold text-cypress">
              {completedCount}/{jobs.length}
            </span>
          </div>
          <button
            type="button"
            onClick={() => void loadJobs()}
            className="border border-sand-border bg-parchment-elevated px-3.5 py-2 text-xs font-medium text-ink transition hover:border-ink hover:bg-parchment"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="border border-ink bg-terracotta px-4 py-2 text-sm font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark"
          >
            New Conversion
          </button>
        </div>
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
          Loading library...
        </div>
      ) : jobs.length === 0 ? (
        <div className="border border-sand-border bg-parchment-elevated bg-halftone-subtle p-10 text-center">
          <h2 className="font-serif text-2xl font-semibold text-ink">Your Library Is Empty</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-ink-muted">
            Start a new conversion with a Markdown or text file to generate chaptered lossless
            audio.
          </p>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="mt-5 border border-ink bg-terracotta px-5 py-2 text-sm font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark"
          >
            New Conversion
          </button>
        </div>
      ) : (
        <div className="space-y-4">
          {jobs.map((job) => {
            const statusMeta = getJobStatusMeta(job.status);
            const isCompleted = job.status === "completed";
            const isActive = ["queued", "processing", "assembling"].includes(job.status);

            return (
              <article
                key={job.id}
                className="border border-sand-border bg-parchment-elevated p-5 shadow-editorial-sm"
              >
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0 space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="font-serif text-2xl font-bold leading-snug text-ink">
                        {job.title}
                      </h2>
                      <span className="border border-sand-border bg-parchment px-2 py-0.5 font-mono text-[11px] uppercase tracking-wide text-ink-muted">
                        {job.category}
                      </span>
                      <span className="border border-sand-border bg-parchment px-2 py-0.5 font-mono text-[11px] uppercase tracking-wide text-ink">
                        .{job.source_format}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-3 font-mono text-xs text-ink-muted">
                      <span>
                        Voice: <strong className="font-semibold text-ink">{job.voice_name}</strong>
                      </span>
                      <span>
                        Chapters:{" "}
                        <strong className="font-semibold text-ink">
                          {job.completed_chapters}/{job.total_chapters}
                        </strong>
                      </span>
                      <span>
                        Duration:{" "}
                        <strong className="font-semibold text-ink">
                          {formatDuration(job.duration_seconds)}
                        </strong>
                      </span>
                    </div>
                  </div>

                  <div className="flex items-center gap-3">
                    <span
                      className={`inline-flex items-center gap-1.5 border px-2.5 py-1 font-mono text-xs font-medium ${statusMeta.badgeClass}`}
                    >
                      <span className={`h-2 w-2 rounded-full ${statusMeta.dotClass}`} />
                      {statusMeta.label}
                    </span>

                    {isCompleted && (
                      <a
                        href={getWavExportUrl(job.id)}
                        download={`${job.slug}.wav`}
                        className="border border-ink bg-terracotta px-3.5 py-1.5 font-mono text-xs font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark"
                      >
                        Download .WAV
                      </a>
                    )}
                  </div>
                </div>

                {isActive && (
                  <div className="mt-4 space-y-1.5 border-t border-sand-border pt-3">
                    <div className="flex items-center justify-between font-mono text-[11px] text-ink-muted">
                      <span>
                        Chunks: {job.completed_chunks}/{job.total_chunks}
                      </span>
                      <span>{job.progress_percent.toFixed(0)}%</span>
                    </div>
                    <div className="h-2 w-full overflow-hidden border border-sand-border bg-parchment bg-halftone-subtle">
                      <div
                        className="h-full bg-terracotta transition-all"
                        style={{ width: `${Math.min(100, Math.max(0, job.progress_percent))}%` }}
                      />
                    </div>
                  </div>
                )}

                {job.status === "failed" && job.error_message && (
                  <p
                    role="alert"
                    className="mt-3 border border-crimson-clay/40 bg-parchment px-3 py-2 font-mono text-xs text-crimson-clay"
                  >
                    {job.error_message}
                  </p>
                )}
              </article>
            );
          })}
        </div>
      )}

      <NewConversionModal
        isOpen={modalOpen}
        onClose={() => setModalOpen(false)}
        onCreated={(created) => {
          setJobs((prev) => [created, ...prev]);
        }}
      />
    </section>
  );
}
