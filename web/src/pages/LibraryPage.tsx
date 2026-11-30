import { useCallback, useEffect, useMemo, useState } from "react";

import { deleteJob, fetchJobs, type JobRecord } from "../api/jobs";
import { ExportDownloadMenu } from "../components/ExportDownloadMenu";
import { NewConversionModal } from "../components/NewConversionModal";

const ACTIVE_POLL_INTERVAL_MS = 2_500;

const DEFAULT_CATEGORY_TABS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "all", label: "All" },
  { id: "books", label: "Books" },
  { id: "articles", label: "Articles" },
  { id: "scripts", label: "Scripts" },
];

const DEFAULT_CATEGORY_IDS = new Set(DEFAULT_CATEGORY_TABS.map((tab) => tab.id));

function formatCategoryLabel(slug: string): string {
  return slug
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function formatDuration(seconds: number | null): string {
  if (seconds === null || Number.isNaN(seconds)) {
    return "—";
  }
  const rounded = Math.max(0, Math.round(seconds));
  const hours = Math.floor(rounded / 3600);
  const mins = Math.floor((rounded % 3600) / 60);
  const secs = rounded % 60;
  if (hours > 0) {
    return `${hours}:${mins.toString().padStart(2, "0")}:${secs.toString().padStart(2, "0")}`;
  }
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export function LibraryPage() {
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [selectedCategory, setSelectedCategory] = useState<string>("all");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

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

  const completedJobs = useMemo(
    () => jobs.filter((job) => job.status === "completed"),
    [jobs]
  );

  const categoryTabs = useMemo(() => {
    const customSlugs = Array.from(
      new Set(
        completedJobs
          .map((job) => job.category.trim().toLowerCase())
          .filter((cat) => cat.length > 0 && !DEFAULT_CATEGORY_IDS.has(cat))
      )
    ).sort();

    return [
      ...DEFAULT_CATEGORY_TABS,
      ...customSlugs.map((slug) => ({
        id: slug,
        label: formatCategoryLabel(slug),
      })),
    ];
  }, [completedJobs]);

  useEffect(() => {
    if (
      selectedCategory !== "all" &&
      !categoryTabs.some((tab) => tab.id === selectedCategory)
    ) {
      setSelectedCategory("all");
    }
  }, [categoryTabs, selectedCategory]);

  const filteredJobs = useMemo(() => {
    if (selectedCategory === "all") {
      return completedJobs;
    }
    return completedJobs.filter(
      (job) => job.category.trim().toLowerCase() === selectedCategory
    );
  }, [completedJobs, selectedCategory]);

  const handleConfirmDelete = async (job: JobRecord) => {
    setDeletingId(job.id);
    setError(null);
    try {
      await deleteJob(job.id);
      setJobs((prev) => prev.filter((item) => item.id !== job.id));
      setConfirmDeleteId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to delete "${job.title}".`);
    } finally {
      setDeletingId(null);
    }
  };

  const selectedTabLabel =
    categoryTabs.find((tab) => tab.id === selectedCategory)?.label ?? selectedCategory;

  return (
    <section className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-sand-border pb-5">
        <div className="space-y-1.5">
          <h1 className="font-serif text-4xl font-bold tracking-tight text-ink">Library</h1>
          <p className="text-sm text-ink-muted">
            Completed audiobooks archived as lossless FLAC masters, ready for on-demand MP3,
            chaptered M4B, or WAV export.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="border border-sand-border bg-parchment-elevated px-3.5 py-2 font-mono text-xs text-ink">
            <span className="text-ink-muted">Archived: </span>
            <span className="font-semibold text-cypress">{completedJobs.length}</span>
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

      <div
        role="tablist"
        aria-label="Library categories"
        className="flex flex-wrap items-center gap-2 border-b border-sand-border pb-3"
      >
        {categoryTabs.map((tab) => {
          const isSelected = tab.id === selectedCategory;
          const count =
            tab.id === "all"
              ? completedJobs.length
              : completedJobs.filter((job) => job.category.trim().toLowerCase() === tab.id).length;

          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isSelected}
              onClick={() => setSelectedCategory(tab.id)}
              className={`inline-flex items-center gap-2 border px-3.5 py-1.5 font-mono text-xs transition ${
                isSelected
                  ? "border-ink bg-terracotta font-semibold text-parchment shadow-editorial-sm"
                  : "border-sand-border bg-parchment-elevated text-ink hover:border-ink hover:bg-parchment"
              }`}
            >
              <span>{tab.label}</span>
              <span
                className={`text-[11px] ${
                  isSelected ? "text-parchment/85" : "text-ink-muted"
                }`}
              >
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {notice && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 border border-cypress/40 bg-parchment-elevated px-4 py-3 text-sm text-cypress"
        >
          <span>{notice}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="font-mono text-xs text-ink-muted hover:text-ink"
          >
            Dismiss
          </button>
        </div>
      )}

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
      ) : completedJobs.length === 0 ? (
        <div className="border border-sand-border bg-parchment-elevated bg-halftone-subtle p-10 text-center">
          <h2 className="font-serif text-2xl font-semibold text-ink">Your Library Is Empty</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-ink-muted">
            Start a new conversion with an EPUB, PDF, Markdown, or text document to archive
            chaptered lossless audio.
          </p>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="mt-5 border border-ink bg-terracotta px-5 py-2 text-sm font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark"
          >
            New Conversion
          </button>
        </div>
      ) : filteredJobs.length === 0 ? (
        <div className="border border-sand-border bg-parchment-elevated bg-halftone-subtle p-10 text-center">
          <h2 className="font-serif text-2xl font-semibold text-ink">
            No Completed Items in {selectedTabLabel}
          </h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-ink-muted">
            Switch to another category or start a new conversion.
          </p>
          <button
            type="button"
            onClick={() => setSelectedCategory("all")}
            className="mt-5 border border-sand-border bg-parchment px-4 py-2 font-mono text-xs font-medium text-ink transition hover:border-ink"
          >
            Show All
          </button>
        </div>
      ) : (
        <div className="space-y-4">
          {filteredJobs.map((job) => {
            const isConfirming = confirmDeleteId === job.id;
            const isDeleting = deletingId === job.id;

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

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-xs text-ink-muted">
                      <span>
                        Voice: <strong className="font-semibold text-ink">{job.voice_name}</strong>
                      </span>
                      <span>
                        Duration:{" "}
                        <strong className="font-semibold text-ink">
                          {formatDuration(job.duration_seconds)}
                        </strong>
                      </span>
                      <span>
                        Chapters:{" "}
                        <strong className="font-semibold text-ink">{job.total_chapters}</strong>
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2.5">
                    <ExportDownloadMenu
                      jobId={job.id}
                      jobSlug={job.slug}
                      onError={(message) => setError(message)}
                    />

                    {isConfirming ? (
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={isDeleting}
                          onClick={() => void handleConfirmDelete(job)}
                          className="border border-crimson-clay bg-crimson-clay px-3 py-1.5 font-mono text-xs font-semibold text-parchment transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {isDeleting ? "Deleting..." : "Confirm Delete"}
                        </button>
                        <button
                          type="button"
                          disabled={isDeleting}
                          onClick={() => setConfirmDeleteId(null)}
                          className="border border-sand-border bg-parchment px-2.5 py-1.5 font-mono text-xs text-ink transition hover:border-ink disabled:opacity-50"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(job.id)}
                        className="border border-crimson-clay/50 bg-parchment px-3 py-1.5 font-mono text-xs font-medium text-crimson-clay transition hover:border-crimson-clay hover:bg-crimson-clay hover:text-parchment"
                      >
                        Delete
                      </button>
                    )}
                  </div>
                </div>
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
          setNotice(`Queued "${created.title}" — track live progress in Active Queue.`);
        }}
      />
    </section>
  );
}
