export interface HubHealthResponse {
  status: string;
  service: string;
  version: string;
  database: string;
}

export async function fetchHubHealth(signal?: AbortSignal): Promise<HubHealthResponse> {
  const response = await fetch("/api/v1/health", { signal });
  if (!response.ok) {
    throw new Error(`Hub health check failed with status ${response.status}`);
  }
  return (await response.json()) as HubHealthResponse;
}
