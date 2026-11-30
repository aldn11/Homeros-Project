import { type DragEvent, type FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  type AggregatedVoice,
  createJob,
  type ExecutionMode,
  fetchVoices,
  type JobRecord,
  type PdfExtractionMode,
} from "../api/jobs";
import { fetchWorkers, type WorkerRecord } from "../api/workers";

interface NewConversionModalProps {
  isOpen: boolean;
  onClose: () => void;
  onCreated: (job: JobRecord) => void;
}

const PRESET_CATEGORIES = [
  { value: "books", label: "Books" },
  { value: "articles", label: "Articles" },
  { value: "scripts", label: "Scripts" },
  { value: "__custom__", label: "Custom Category..." },
] as const;

const SUPPORTED_EXTENSIONS = [".epub", ".pdf", ".md", ".txt"] as const;

function isSupportedDocumentFile(file: File): boolean {
  const lower = file.name.toLowerCase();
  return SUPPORTED_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

function isPdfFile(file: File | null): boolean {
  return file !== null && file.name.toLowerCase().endsWith(".pdf");
}

function voiceOptionKey(voice: AggregatedVoice): string {
  return `${voice.engine}::${voice.voice_id}::${voice.voice_hash}`;
}

export function NewConversionModal({ isOpen, onClose, onCreated }: NewConversionModalProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [voices, setVoices] = useState<AggregatedVoice[]>([]);
  const [workers, setWorkers] = useState<WorkerRecord[]>([]);
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [pdfMode, setPdfMode] = useState<PdfExtractionMode>("standard");
  const [isDragging, setIsDragging] = useState(false);
  const [title, setTitle] = useState("");
  const [categoryPreset, setCategoryPreset] = useState<string>("books");
  const [customCategory, setCustomCategory] = useState("");
  const [selectedVoiceKey, setSelectedVoiceKey] = useState("");
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("dedicated");
  const [targetWorkerId, setTargetWorkerId] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) {
      return;
    }

    const controller = new AbortController();
    setLoadingCatalog(true);
    setCatalogError(null);
    setFormError(null);

    Promise.all([fetchVoices(controller.signal), fetchWorkers(controller.signal)])
      .then(([loadedVoices, loadedWorkers]) => {
        setVoices(loadedVoices);
        setWorkers(loadedWorkers);
        if (loadedVoices.length > 0) {
          setSelectedVoiceKey((prev) =>
            loadedVoices.some((v) => voiceOptionKey(v) === prev)
              ? prev
              : voiceOptionKey(loadedVoices[0])
          );
        } else {
          setSelectedVoiceKey("");
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setCatalogError(err instanceof Error ? err.message : "Failed to load voices and workers.");
      })
      .finally(() => {
        setLoadingCatalog(false);
      });

    return () => {
      controller.abort();
    };
  }, [isOpen]);

  const selectedVoice = useMemo(
    () => voices.find((v) => voiceOptionKey(v) === selectedVoiceKey) ?? null,
    [voices, selectedVoiceKey]
  );

  const eligibleWorkers = useMemo(() => {
    if (!selectedVoice) {
      return [];
    }
    const allowed = new Set(selectedVoice.worker_ids);
    return workers.filter(
      (worker) => allowed.has(worker.id) && (worker.status === "online" || worker.status === "busy")
    );
  }, [workers, selectedVoice]);

  useEffect(() => {
    if (targetWorkerId && !eligibleWorkers.some((w) => w.id === targetWorkerId)) {
      setTargetWorkerId("");
    }
    if (executionMode === "distributed" && eligibleWorkers.length < 1) {
      setExecutionMode("dedicated");
    }
  }, [eligibleWorkers, targetWorkerId, executionMode]);

  if (!isOpen) {
    return null;
  }

  const isPdfSelected = isPdfFile(selectedFile);

  const acceptFile = (file: File | undefined) => {
    if (!file) {
      return;
    }
    if (!isSupportedDocumentFile(file)) {
      setFormError("Supported document formats are .epub, .pdf, .md, and .txt.");
      return;
    }
    setSelectedFile(file);
    if (!isPdfFile(file)) {
      setPdfMode("standard");
    }
    setFormError(null);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIsDragging(false);
    acceptFile(event.dataTransfer.files?.[0]);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selectedFile) {
      setFormError("Please select an .epub, .pdf, .md, or .txt file to convert.");
      return;
    }
    if (!selectedVoice) {
      setFormError("No online voice available. Ensure at least one Worker is online.");
      return;
    }

    const resolvedCategory =
      categoryPreset === "__custom__" ? customCategory.trim() || "books" : categoryPreset;

    setSubmitting(true);
    setFormError(null);
    try {
      const created = await createJob({
        file: selectedFile,
        title: title.trim() || undefined,
        category: resolvedCategory,
        engine: selectedVoice.engine,
        voice_id: selectedVoice.voice_id,
        voice_hash: selectedVoice.voice_hash,
        execution_mode: executionMode,
        target_worker_id: executionMode === "dedicated" ? targetWorkerId || null : null,
        pdf_mode: isPdfSelected ? pdfMode : undefined,
      });
      setSelectedFile(null);
      setPdfMode("standard");
      setTitle("");
      setCustomCategory("");
      setExecutionMode("dedicated");
      setTargetWorkerId("");
      onCreated(created);
      onClose();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to start conversion.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="new-conversion-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-4"
    >
      <div className="w-full max-w-xl border border-ink bg-parchment-elevated shadow-editorial">
        <div className="flex items-start justify-between border-b border-sand-border bg-parchment bg-halftone-subtle px-6 py-4">
          <div>
            <h2
              id="new-conversion-title"
              className="font-serif text-3xl font-bold tracking-tight text-ink"
            >
              New Conversion
            </h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              Upload an EPUB, PDF, Markdown, or plain text document to synthesize lossless FLAC
              chapters.
            </p>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="border border-sand-border bg-parchment px-2.5 py-1 font-mono text-xs text-ink transition hover:border-ink"
          >
            Esc
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-5 p-6">
          <div>
            <span className="mb-1.5 block text-xs font-semibold uppercase tracking-wider text-ink-muted">
              Source Document (.epub, .pdf, .md, .txt)
            </span>
            <div
              onDragOver={(event) => {
                event.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={handleDrop}
              onClick={() => fileInputRef.current?.click()}
              className={`cursor-pointer border border-dashed p-5 text-center transition ${
                isDragging
                  ? "border-terracotta bg-ochre-light/20"
                  : "border-sand-border bg-parchment hover:border-ink"
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".epub,.pdf,.md,.txt,application/epub+zip,application/pdf,text/markdown,text/plain"
                aria-label="Source Document"
                onChange={(event) => acceptFile(event.target.files?.[0])}
                className="sr-only"
              />
              {selectedFile ? (
                <div className="space-y-1">
                  <p className="font-mono text-sm font-semibold text-ink">{selectedFile.name}</p>
                  <p className="font-mono text-xs text-ink-muted">
                    {(selectedFile.size / 1024).toFixed(1)} KB — Click or drop to replace
                  </p>
                </div>
              ) : (
                <div className="space-y-1">
                  <p className="text-sm font-medium text-ink">
                    Drop an <span className="font-mono">.epub</span>,{" "}
                    <span className="font-mono">.pdf</span>,{" "}
                    <span className="font-mono">.md</span>, or{" "}
                    <span className="font-mono">.txt</span> file here, or click to browse
                  </p>
                  <p className="text-xs text-ink-muted">
                    EPUB spine chapters and Markdown headings (# / ##) split automatically.
                  </p>
                </div>
              )}
            </div>
          </div>

          {isPdfSelected && (
            <label className="block space-y-1.5 border border-sand-border bg-parchment p-3 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              <span>PDF Extraction Mode</span>
              <select
                value={pdfMode}
                onChange={(event) => setPdfMode(event.target.value as PdfExtractionMode)}
                className="w-full border border-sand-border bg-parchment-elevated px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink focus:border-terracotta focus:outline-none"
              >
                <option value="standard">Standard</option>
                <option value="academic">Academic / Multi-column</option>
              </select>
              <span className="block text-[11px] font-normal normal-case tracking-normal text-ink-muted">
                Academic mode crops top/bottom 7% margins and reads left column before right column.
              </span>
            </label>
          )}

          <div className="grid gap-4 sm:grid-cols-2">
            <label className="space-y-1.5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              <span>Title (Optional)</span>
              <input
                type="text"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="Defaults to filename"
                className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink placeholder:text-ink-muted/60 focus:border-terracotta focus:outline-none"
              />
            </label>

            <label className="space-y-1.5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              <span>Category</span>
              <select
                value={categoryPreset}
                onChange={(event) => setCategoryPreset(event.target.value)}
                className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink focus:border-terracotta focus:outline-none"
              >
                {PRESET_CATEGORIES.map((cat) => (
                  <option key={cat.value} value={cat.value}>
                    {cat.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {categoryPreset === "__custom__" && (
            <label className="block space-y-1.5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              <span>Custom Category</span>
              <input
                type="text"
                value={customCategory}
                onChange={(event) => setCustomCategory(event.target.value)}
                placeholder="e.g. essays, lectures"
                className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink placeholder:text-ink-muted/60 focus:border-terracotta focus:outline-none"
              />
            </label>
          )}

          {catalogError && (
            <p
              role="alert"
              className="border border-crimson-clay/40 bg-parchment px-3 py-2 text-xs text-crimson-clay"
            >
              {catalogError}
            </p>
          )}

          <div className="space-y-4">
            <label className="block space-y-1.5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              <span>Narrator Voice</span>
              <select
                value={selectedVoiceKey}
                disabled={loadingCatalog || voices.length === 0}
                onChange={(event) => setSelectedVoiceKey(event.target.value)}
                className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink focus:border-terracotta focus:outline-none disabled:opacity-60"
              >
                {loadingCatalog ? (
                  <option value="">Loading voices...</option>
                ) : voices.length === 0 ? (
                  <option value="">No online voices found</option>
                ) : (
                  voices.map((voice) => (
                    <option key={voiceOptionKey(voice)} value={voiceOptionKey(voice)}>
                      {voice.name} ({voice.lang}) — {voice.worker_count}{" "}
                      {voice.worker_count === 1 ? "worker" : "workers"}
                      {voice.is_custom ? " [Custom]" : ""}
                    </option>
                  ))
                )}
              </select>
            </label>

            <fieldset className="space-y-2">
              <legend className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                Execution Mode
              </legend>
              <div
                role="radiogroup"
                aria-label="Execution Mode"
                className="grid gap-3 sm:grid-cols-2"
              >
                <button
                  type="button"
                  role="radio"
                  aria-checked={executionMode === "dedicated"}
                  onClick={() => setExecutionMode("dedicated")}
                  className={`border p-3 text-left transition ${
                    executionMode === "dedicated"
                      ? "border-terracotta bg-parchment shadow-editorial-sm"
                      : "border-sand-border bg-parchment/60 hover:border-ink"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-ink">Dedicated (1 Worker)</span>
                    <span
                      className={`h-2.5 w-2.5 border ${
                        executionMode === "dedicated"
                          ? "border-terracotta bg-terracotta"
                          : "border-sand-border bg-parchment"
                      }`}
                    />
                  </div>
                  <p className="mt-1 text-xs text-ink-muted">
                    Assigns chunks sequentially to one specific worker or auto-picks first idle.
                  </p>
                </button>

                <button
                  type="button"
                  role="radio"
                  aria-checked={executionMode === "distributed"}
                  disabled={loadingCatalog || !selectedVoice || eligibleWorkers.length < 1}
                  onClick={() => setExecutionMode("distributed")}
                  className={`border p-3 text-left transition disabled:cursor-not-allowed disabled:opacity-50 ${
                    executionMode === "distributed"
                      ? "border-terracotta bg-parchment shadow-editorial-sm"
                      : "border-sand-border bg-parchment/60 hover:border-ink"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-ink">
                      Distributed (Multi-Worker)
                    </span>
                    <span
                      className={`h-2.5 w-2.5 border ${
                        executionMode === "distributed"
                          ? "border-terracotta bg-terracotta"
                          : "border-sand-border bg-parchment"
                      }`}
                    />
                  </div>
                  <p className="mt-1 font-mono text-xs text-ink-muted">
                    {eligibleWorkers.length} eligible online{" "}
                    {eligibleWorkers.length === 1 ? "worker" : "workers"} matching voice hash
                  </p>
                </button>
              </div>
            </fieldset>

            {executionMode === "dedicated" ? (
              <label className="block space-y-1.5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
                <span>Dedicated Worker</span>
                <select
                  value={targetWorkerId}
                  disabled={loadingCatalog || !selectedVoice}
                  onChange={(event) => setTargetWorkerId(event.target.value)}
                  className="w-full border border-sand-border bg-parchment px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink focus:border-terracotta focus:outline-none disabled:opacity-60"
                >
                  <option value="">Auto (First Idle)</option>
                  {eligibleWorkers.map((worker) => (
                    <option key={worker.id} value={worker.id}>
                      {worker.name} ({worker.device_type.toUpperCase()})
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              selectedVoice && (
                <div className="border border-sand-border bg-parchment px-3 py-2.5 text-xs text-ink-muted">
                  Chunks will dispatch concurrently across{" "}
                  <span className="font-mono font-semibold text-ink">
                    {eligibleWorkers.length}
                  </span>{" "}
                  eligible online {eligibleWorkers.length === 1 ? "worker" : "workers"} matching
                  hash{" "}
                  <span className="font-mono text-ink">
                    {selectedVoice.voice_hash.slice(0, 12)}
                  </span>
                  .
                </div>
              )
            )}
          </div>

          {formError && (
            <p
              role="alert"
              className="border border-crimson-clay/40 bg-parchment px-3 py-2 text-xs font-medium text-crimson-clay"
            >
              {formError}
            </p>
          )}

          <div className="flex items-center justify-end gap-3 border-t border-sand-border pt-4">
            <button
              type="button"
              onClick={onClose}
              className="border border-sand-border bg-parchment px-4 py-2 text-sm font-medium text-ink transition hover:border-ink"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || loadingCatalog || voices.length === 0}
              className="border border-ink bg-terracotta px-5 py-2 text-sm font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? "Uploading..." : "Start Conversion"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
