export interface AggregatedVoice {
  engine: string;
  voice_id: string;
  name: string;
  lang: string;
  voice_hash: string;
  is_custom: boolean;
  worker_ids: string[];
  worker_count: number;
}

export interface JobRecord {
  id: string;
  title: string;
  slug: string;
  category: string;
  source_filename: string;
  source_format: string;
  pdf_mode: string | null;
  engine: string;
  voice_id: string;
  voice_name: string;
  voice_hash: string;
  speed: number;
  execution_mode: string;
  target_worker_id: string | null;
  status: "queued" | "processing" | "assembling" | "completed" | "failed" | "cancelled" | string;
  error_message: string | null;
  total_chapters: number;
  completed_chapters: number;
  total_chunks: number;
  completed_chunks: number;
  progress_percent: number;
  current_chapter_index: number | null;
  current_chapter_percent: number;
  active_worker_names: string[];
  duration_seconds: number | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export type PdfExtractionMode = "standard" | "academic";
export type ExecutionMode = "dedicated" | "distributed";

export interface CreateJobPayload {
  file: File;
  title?: string;
  category: string;
  engine: string;
  voice_id: string;
  voice_hash: string;
  speed?: number;
  execution_mode?: ExecutionMode;
  target_worker_id?: string | null;
  pdf_mode?: PdfExtractionMode;
}

async function parseErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const data = (await response.json()) as { detail?: unknown };
    if (typeof data.detail === "string" && data.detail.trim()) {
      return data.detail;
    }
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      const first = data.detail[0] as { msg?: string };
      if (first?.msg) {
        return first.msg;
      }
    }
  } catch {
    // ignore JSON parse failure
  }
  return fallback;
}

export async function fetchVoices(signal?: AbortSignal): Promise<AggregatedVoice[]> {
  const response = await fetch("/api/v1/voices", { signal });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load voices (${response.status})`));
  }
  return (await response.json()) as AggregatedVoice[];
}

export async function fetchJobs(signal?: AbortSignal): Promise<JobRecord[]> {
  const response = await fetch("/api/v1/jobs", { signal });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load jobs (${response.status})`));
  }
  return (await response.json()) as JobRecord[];
}

export async function createJob(payload: CreateJobPayload): Promise<JobRecord> {
  const formData = new FormData();
  formData.append("file", payload.file);
  if (payload.title && payload.title.trim()) {
    formData.append("title", payload.title.trim());
  }
  formData.append("category", payload.category);
  formData.append("engine", payload.engine);
  formData.append("voice_id", payload.voice_id);
  formData.append("voice_hash", payload.voice_hash);
  const executionMode = payload.execution_mode ?? "dedicated";
  formData.append("speed", String(payload.speed ?? 1.0));
  formData.append("execution_mode", executionMode);
  if (executionMode === "dedicated" && payload.target_worker_id) {
    formData.append("target_worker_id", payload.target_worker_id);
  }
  if (payload.pdf_mode) {
    formData.append("pdf_mode", payload.pdf_mode);
  }

  const response = await fetch("/api/v1/jobs", {
    method: "POST",
    body: formData,
  });
  if (!response.ok) {
    throw new Error(
      await parseErrorMessage(response, `Failed to create conversion job (${response.status})`)
    );
  }
  return (await response.json()) as JobRecord;
}

export function getWavExportUrl(jobId: string): string {
  return `/api/v1/jobs/${encodeURIComponent(jobId)}/export?format=wav`;
}
