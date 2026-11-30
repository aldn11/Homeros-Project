import { useEffect, useRef, useState } from "react";

import { downloadJobExport, type ExportFormat } from "../api/jobs";

interface ExportDownloadMenuProps {
  jobId: string;
  jobSlug: string;
  onError?: (message: string) => void;
}

const FORMAT_OPTIONS: ReadonlyArray<{
  format: ExportFormat;
  label: string;
  detail: string;
}> = [
  { format: "mp3", label: ".mp3", detail: "128k mono" },
  { format: "m4b", label: ".m4b (Chapters)", detail: "AAC 96k" },
  { format: "wav", label: ".wav", detail: "24kHz PCM" },
];

export function ExportDownloadMenu({ jobId, jobSlug, onError }: ExportDownloadMenuProps) {
  const [open, setOpen] = useState(false);
  const [activeFormat, setActiveFormat] = useState<ExportFormat | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    const handleMouseDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const handleSelectFormat = async (format: ExportFormat) => {
    setOpen(false);
    setActiveFormat(format);
    try {
      const { blob, filename } = await downloadJobExport(jobId, format, `${jobSlug}.${format}`);
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (err) {
      const message = err instanceof Error ? err.message : `Failed to download .${format}.`;
      onError?.(message);
    } finally {
      setActiveFormat(null);
    }
  };

  const isExporting = activeFormat !== null;

  return (
    <div ref={containerRef} className="relative inline-block">
      <button
        type="button"
        disabled={isExporting}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="inline-flex items-center gap-2 border border-ink bg-terracotta px-3.5 py-1.5 font-mono text-xs font-semibold text-parchment shadow-editorial-sm transition hover:bg-terracotta-dark disabled:cursor-wait disabled:opacity-80"
      >
        {isExporting ? (
          <>
            <span
              aria-hidden="true"
              className="h-2 w-2 animate-ping rounded-full bg-parchment"
            />
            <span>Transcoding .{activeFormat}...</span>
          </>
        ) : (
          <>
            <span>Download</span>
            <span aria-hidden="true" className="text-[10px]">
              ▾
            </span>
          </>
        )}
      </button>

      {open && !isExporting && (
        <div
          role="menu"
          aria-label="Export format options"
          className="absolute right-0 z-20 mt-1.5 w-48 border border-ink bg-parchment-elevated py-1 shadow-editorial"
        >
          {FORMAT_OPTIONS.map((option) => (
            <button
              key={option.format}
              type="button"
              role="menuitem"
              onClick={() => void handleSelectFormat(option.format)}
              className="flex w-full items-center justify-between px-3 py-2 text-left font-mono text-xs text-ink transition hover:bg-ochre-light/30"
            >
              <span className="font-semibold">{option.label}</span>
              <span className="text-[10px] text-ink-muted">{option.detail}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
