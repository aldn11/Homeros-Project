export interface WorkerVoice {
  id: string;
  name: string;
  lang: string;
  voice_hash: string;
  is_custom: boolean;
}

export interface WorkerRecord {
  id: string;
  name: string;
  base_url: string;
  is_local: boolean;
  status: "online" | "offline" | "busy" | string;
  engine: string | null;
  device_type: string;
  voices: WorkerVoice[];
  last_seen_at: string | null;
  created_at: string;
}

export interface RegisterWorkerPayload {
  name: string;
  base_url: string;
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

export async function fetchWorkers(signal?: AbortSignal): Promise<WorkerRecord[]> {
  const response = await fetch("/api/v1/workers", { signal });
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, `Failed to load workers (${response.status})`));
  }
  return (await response.json()) as WorkerRecord[];
}

export async function registerWorker(payload: RegisterWorkerPayload): Promise<WorkerRecord> {
  const response = await fetch("/api/v1/workers", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(
      await parseErrorMessage(response, `Failed to register worker (${response.status})`)
    );
  }
  return (await response.json()) as WorkerRecord;
}

export async function deleteWorker(workerId: string): Promise<void> {
  const response = await fetch(`/api/v1/workers/${encodeURIComponent(workerId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    throw new Error(
      await parseErrorMessage(response, `Failed to remove worker (${response.status})`)
    );
  }
}
