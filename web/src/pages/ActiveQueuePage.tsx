import { useCallback, useEffect, useRef, useState } from "react";

import {
  useHubEvents,
  type JobCompletedEvent,
  type JobFailedEvent,
  type JobProgressEvent,
  type SseConnectionState,
} from "../api/events";
import { cancelJob, fetchJobs, getWavExportUrl, retryJob, type JobRecord } from "../api/jobs";

const QUEUE_VISIBLE_STATUSES = new Set(["queued", "processing", "assembling", "failed"]);
const CANCELLABLE_STATUSES = new Set(["queued", "processing", "assembling"]);
const RETRYABLE_STATUSES = new Set(["failed", "cancelled"]);

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(100, Math.max(0, value));
}

function resolveProgressPercent(
  event: Pick<JobProgressEvent, "status" | "completed_chunks" | "total_chunks" | "progress_percent">
): number {
  if (typeof event.progress_percent === "number" && Number.isFinite(event.progress_percent)) {
    return clampPercent(event.progress_percent);
  }
  if (event.status === "completed") {
    return 100;
  }
  if (event.total_chunks > 0) {
    return clampPercent(Math.round((event.completed_chunks / event.total_chunks) * 1000) / 10);
  }
  return 0;
}

function getActiveWorkers(job: JobRecord): string[] {
  return Array.isArray(job.active_worker_names) ? job.active_worker_names : [];
}

function getStatusMeta(status: string): { label: string; badgeClass: string; dotClass: string } {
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
    case "cancelled":
      return {
        label: "Cancelled",
        badgeClass: "border-sand-border bg-parchment text-ink-muted",
        dotClass: "bg-ink-muted",
      };
    default:
      return {
        label: status,
        badgeClass: "border-sand-border bg-parchment text-ink-muted",
        dotClass: "bg-ink-muted",
      };
  }
}

function getStreamBadge(state: SseConnectionState): {
  label: string;
  badgeClass: string;
  dotClass: string;
} {
  switch (state) {
    case "connected":
      return {
        label: "Live Stream",
        badgeClass: "border-cypress/40 bg-parchment-elevated text-cypress",
        dotClass: "bg-cypress",
      };
    case "reconnecting":
      return {
        label: "Reconnecting",
        badgeClass: "border-amber-gold/40 bg-parchment-elevated text-amber-gold",
        dotClass: "bg-amber-gold animate-pulse",
      };
    default:
      return {
        label: "Connecting",
        badgeClass: "border-sand-border bg-parchment-elevated text-ink-muted",
        dotClass: "bg-ink-muted animate-pulse",
      };
  }
}

function getExecutionModeLabel(mode: string): string {
  return mode.toLowerCase() === "distributed" ? "Distributed" : "Dedicated";
}

function formatDuration(seconds: number | null): string {
  if (seconds === null || Number.isNaN(seconds)) {
    return "—";
  }
  const rounded = Math.max(0, Math.round(seconds));
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export function ActiveQueuePage() {
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const knownJobIdsRef = useRef<Set<string>>(new Set());
  knownJobIdsRef.current = new Set(jobs.map((job) => job.id));
  const [sessionRetainedIds, setSessionRetainedIds] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyJobIds, setBusyJobIds] = useState<Set<string>>(() => new Set());

  const loadJobs = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await fetchJobs(signal);
      knownJobIdsRef.current = new Set(data.map((job) => job.id));
      setJobs(data);
      setError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load active queue.");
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

  const applyJobPatch = useCallback(
    (
      jobId: string,
      updater: (existing: JobRecord) => JobRecord,
      options?: { retainInSession?: boolean }
    ) => {
      if (options?.retainInSession) {
        setSessionRetainedIds((prev) => {
          if (prev.has(jobId)) {
            return prev;
          }
          const next = new Set(prev);
          next.add(jobId);
          return next;
        });
      }

      if (!knownJobIdsRef.current.has(jobId)) {
        void loadJobs();
        return;
      }

      setJobs((prev) => prev.map((job) => (job.id === jobId ? updater(job) : job)));
    },
    [loadJobs]
  );

  const handleJobProgress = useCallback(
    (event: JobProgressEvent) => {
      const progressPercent = resolveProgressPercent(event);
      const workers = Array.isArray(event.active_workers) ? event.active_workers : [];
      applyJobPatch(
        event.job_id,
        (job) => ({
          ...job,
          status: event.status,
          completed_chunks: event.completed_chunks,
          total_chunks: event.total_chunks,
          completed_chapters: event.completed_chapters ?? job.completed_chapters,
          total_chapters: event.total_chapters ?? job.total_chapters,
          progress_percent: progressPercent,
          current_chapter_index: event.current_chapter_index,
          current_chapter_percent: clampPercent(event.current_chapter_percent),
          active_worker_names: workers,
        }),
        { retainInSession: event.status === "cancelled" || event.status === "completed" }
      );
    },
    [applyJobPatch]
  );

  const handleJobCompleted = useCallback(
    (event: JobCompletedEvent) => {
      applyJobPatch(
        event.job_id,
        (job) => ({
          ...job,
          status: "completed",
          completed_chunks: event.completed_chunks,
          total_chunks: event.total_chunks,
          completed_chapters: event.completed_chapters ?? job.total_chapters,
          total_chapters: event.total_chapters ?? job.total_chapters,
          progress_percent: 100,
          current_chapter_index: event.current_chapter_index ?? job.total_chapters,
          current_chapter_percent: 100,
          active_worker_names: [],
          duration_seconds: event.duration_seconds ?? job.duration_seconds,
          error_message: null,
        }),
        { retainInSession: true }
      );
    },
    [applyJobPatch]
  );

  const handleJobFailed = useCallback(
    (event: JobFailedEvent) => {
      applyJobPatch(event.job_id, (job) => ({
        ...job,
        status: "failed",
        completed_chunks: event.completed_chunks,
        total_chunks: event.total_chunks,
        completed_chapters: event.completed_chapters ?? job.completed_chapters,
        total_chapters: event.total_chapters ?? job.total_chapters,
        progress_percent: resolveProgressPercent(event),
        current_chapter_index: event.current_chapter_index,
        current_chapter_percent: clampPercent(event.current_chapter_percent),
        active_worker_names: [],
        error_message: event.error_message ?? job.error_message ?? "Conversion failed.",
      }));
    },
    [applyJobPatch]
  );

  const connectionState = useHubEvents({
    onJobProgress: handleJobProgress,
    onJobCompleted: handleJobCompleted,
    onJobFailed: handleJobFailed,
    onOpen: (needsResync) => {
      if (needsResync) {
        void loadJobs();
      }
    },
  });

  const handleCancel = async (jobId: string) => {
    setBusyJobIds((prev) => new Set(prev).add(jobId));
    setError(null);
    try {
      const updated = await cancelJob(jobId);
      setSessionRetainedIds((prev) => new Set(prev).add(jobId));
      setJobs((prev) => prev.map((job) => (job.id === jobId ? updated : job)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to cancel job.");
    } finally {
      setBusyJobIds((prev) => {
        const next = new Set(prev);
        next.delete(jobId);
        return next;
      });
    }
  };

  const handleRetry = async (jobId: string) => {
    setBusyJobIds((prev) => new Set(prev).add(jobId));
    setError(null);
    try {
      const updated = await retryJob(jobId);
      setJobs((prev) => prev.map((job) => (job.id === jobId ? updated : job)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to retry job.");
    } finally {
      setBusyJobIds((prev) => {
        const next = new Set(prev);
        next.delete(jobId);
        return next;
      });
    }
  };

  const visibleJobs = jobs.filter(
    (job) => QUEUE_VISIBLE_STATUSES.has(job.status) || sessionRetainedIds.has(job.id)
  );
  const inFlightCount = visibleJobs.filter((job) => CANCELLABLE_STATUSES.has(job.status)).length;
  const streamBadge = getStreamBadge(connectionState);

  return (
    <section className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-sand-border pb-5">
        <div className="space-y-1.5">
          <h1 className="font-serif text-4xl font-bold tracking-tight text-ink">Active Queue</h1>
          <p className="text-sm text-ink-muted">
            Real-time synthesis progress across dedicated and distributed workers.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <span
            className={`inline-flex items-center gap-1.5 border px-3 py-1.5 font-mono text-xs font-medium ${streamBadge.badgeClass}`}
          >
            <span className={`h-2 w-2 rounded-full ${streamBadge.dotClass}`} />
            {streamBadge.label}
          </span>

          <div className="border border-sand-border bg-parchment-elevated px-3.5 py-1.5 font-mono text-xs text-ink">
            <span className="text-ink-muted">Active: </span>
            <span className="font-semibold text-amber-gold">{inFlightCount}</span>
          </div>

          <button
            type="button"
            onClick={() => void loadJobs()}
            className="border border-sand-border bg-parchment-elevated px-3.5 py-1.5 text-xs font-medium text-ink transition hover:border-ink hover:bg-parchment"
          >
            Refresh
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
          Loading active queue...
        </div>
      ) : visibleJobs.length === 0 ? (
        <div className="border border-sand-border bg-parchment-elevated bg-halftone-subtle p-10 text-center">
          <h2 className="font-serif text-2xl font-semibold text-ink">Queue Is Idle</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-ink-muted">
            No documents are currently queued, processing, or awaiting retry. Start a new conversion
            from the Library view to monitor synthesis live here.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {visibleJobs.map((job) => {
            const statusMeta = getStatusMeta(job.status);
            const activeWorkers = getActiveWorkers(job);
            const isBusy = busyJobIds.has(job.id);
            const canCancel = CANCELLABLE_STATUSES.has(job.status);
            const canRetry = RETRYABLE_STATUSES.has(job.status);
            const isCompleted = job.status === "completed";
            const overallPct = clampPercent(job.progress_percent);
            const chapterPct = clampPercent(job.current_chapter_percent);
            const chapterLabel =
              job.current_chapter_index !== null ? `Chapter ${job.current_chapter_index}` : "Chapter";
            const modeLabel = getExecutionModeLabel(job.execution_mode);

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
                      <span
                        className={`border px-2 py-0.5 font-mono text-[11px] font-medium ${
                          modeLabel === "Distributed"
                            ? "border-terracotta/50 bg-ochre-light/25 text-ink"
                            : "border-sand-border bg-parchment text-ink"
                        }`}
                      >
                        {modeLabel}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-xs text-ink-muted">
                      <span>
                        Voice: <strong className="font-semibold text-ink">{job.voice_name}</strong>
                      </span>
                      <span>
                        Chapters:{" "}
                        <strong className="font-semibold text-ink">
                          {job.completed_chapters}/{job.total_chapters}
                        </strong>
                      </span>
                      {isCompleted && (
                        <span>
                          Duration:{" "}
                          <strong className="font-semibold text-ink">
                            {formatDuration(job.duration_seconds)}
                          </strong>
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2.5">
                    <span
                      className={`inline-flex items-center gap-1.5 border px-2.5 py-1 font-mono text-xs font-medium ${statusMeta.badgeClass}`}
                    >
                      <span className={`h-2 w-2 rounded-full ${statusMeta.dotClass}`} />
                      {statusMeta.label}
                    </span>

                    {canCancel && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleCancel(job.id)}
                        className="border border-crimson-clay/50 bg-parchment px-3 py-1 font-mono text-xs font-medium text-crimson-clay transition hover:border-crimson-clay hover:bg-crimson-clay hover:text-parchment disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {isBusy ? "Cancelling..." : "Cancel"}
                      </button>
                    )}

                    {canRetry && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleRetry(job.id)}
                        className="border border-ink bg-terracotta px-3 py-1 font-mono text-xs font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {isBusy ? "Retrying..." : "Retry"}
                      </button>
                    )}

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

                <div className="mt-4 grid gap-4 border-t border-sand-border pt-4 md:grid-cols-2">
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between font-mono text-[11px] text-ink-muted">
                      <span>
                        Overall ({job.completed_chunks}/{job.total_chunks} chunks)
                      </span>
                      <span className="font-semibold text-ink">{Math.round(overallPct)}%</span>
                    </div>
                    <div
                      role="progressbar"
                      aria-label={`Overall progress for ${job.title}`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={Math.round(overallPct)}
                      className="h-2.5 w-full overflow-hidden border border-sand-border bg-parchment bg-halftone-subtle"
                    >
                      <div
                        className={`h-full transition-all duration-300 ${
                          isCompleted ? "bg-cypress" : "bg-terracotta"
                        }`}
                        style={{ width: `${overallPct}%` }}
                      />
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between font-mono text-[11px] text-ink-muted">
                      <span>{chapterLabel}</span>
                      <span className="font-semibold text-ink">{Math.round(chapterPct)}%</span>
                    </div>
                    <div
                      role="progressbar"
                      aria-label={`Current chapter progress for ${job.title}`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={Math.round(chapterPct)}
                      className="h-2.5 w-full overflow-hidden border border-sand-border bg-parchment bg-halftone-subtle"
                    >
                      <div
                        className={`h-full transition-all duration-300 ${
                          isCompleted ? "bg-cypress" : "bg-amber-gold"
                        }`}
                        style={{ width: `${chapterPct}%` }}
                      />
                    </div>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-2 font-mono text-xs text-ink-muted">
                  <span>Active Workers:</span>
                  {activeWorkers.length > 0 ? (
                    activeWorkers.map((workerName) => (
                      <span
                        key={workerName}
                        className="border border-sand-border bg-parchment px-2 py-0.5 text-[11px] font-medium text-ink"
                      >
                        {workerName}
                      </span>
                    ))
                  ) : (
                    <span className="text-[11px] italic text-ink-muted">
                      {job.status === "queued"
                        ? "Waiting for eligible worker"
                        : job.status === "assembling"
                          ? "Assembling chapter master"
                          : "None"}
                    </span>
                  )}
                </div>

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
    </section>
  );
}
