import { useEffect, useRef, useState } from "react";

export interface JobProgressEvent {
  job_id: string;
  status: string;
  completed_chunks: number;
  total_chunks: number;
  completed_chapters?: number;
  total_chapters?: number;
  progress_percent?: number;
  current_chapter_index: number | null;
  current_chapter_percent: number;
  active_workers: string[];
}

export interface JobCompletedEvent extends JobProgressEvent {
  duration_seconds?: number | null;
}

export interface JobFailedEvent extends JobProgressEvent {
  error_message?: string | null;
}

export interface WorkerUpdatedEvent {
  worker_id: string;
  status: string;
  device_type: string;
}

export type SseConnectionState = "connecting" | "connected" | "reconnecting";

interface HubEventHandlers {
  onJobProgress?: (event: JobProgressEvent) => void;
  onJobCompleted?: (event: JobCompletedEvent) => void;
  onJobFailed?: (event: JobFailedEvent) => void;
  onWorkerUpdated?: (event: WorkerUpdatedEvent) => void;
  onOpen?: (needsResync: boolean) => void;
  onConnectionStateChange?: (state: SseConnectionState) => void;
}

interface SubscribeOptions {
  url?: string;
  initialRetryDelayMs?: number;
  maxRetryDelayMs?: number;
}

const DEFAULT_EVENTS_URL = "/api/v1/events";
const DEFAULT_INITIAL_RETRY_MS = 1_000;
const DEFAULT_MAX_RETRY_MS = 10_000;

function parseEventData<T>(event: Event): T | null {
  const message = event as MessageEvent<string>;
  if (typeof message.data !== "string" || !message.data) {
    return null;
  }
  try {
    return JSON.parse(message.data) as T;
  } catch {
    return null;
  }
}

function subscribeToHubEvents(
  handlers: HubEventHandlers,
  options: SubscribeOptions = {}
): () => void {
  const url = options.url ?? DEFAULT_EVENTS_URL;
  const initialRetryDelayMs = options.initialRetryDelayMs ?? DEFAULT_INITIAL_RETRY_MS;
  const maxRetryDelayMs = options.maxRetryDelayMs ?? DEFAULT_MAX_RETRY_MS;

  let disposed = false;
  let hasConnectedOnce = false;
  let hadError = false;
  let retryDelayMs = initialRetryDelayMs;
  let source: EventSource | null = null;
  let reconnectTimer: number | null = null;

  const clearReconnectTimer = () => {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const closeSource = () => {
    if (source !== null) {
      source.close();
      source = null;
    }
  };

  const bindJsonListener = <T,>(
    target: EventSource,
    eventType: string,
    callback?: (payload: T) => void
  ) => {
    target.addEventListener(eventType, (event) => {
      if (disposed || !callback) {
        return;
      }
      const payload = parseEventData<T>(event);
      if (payload) {
        callback(payload);
      }
    });
  };

  const connect = () => {
    if (disposed || typeof EventSource === "undefined") {
      return;
    }

    handlers.onConnectionStateChange?.(hasConnectedOnce || hadError ? "reconnecting" : "connecting");
    const nextSource = new EventSource(url);
    source = nextSource;

    nextSource.addEventListener("open", () => {
      if (disposed || source !== nextSource) {
        return;
      }
      const needsResync = hasConnectedOnce || hadError;
      hasConnectedOnce = true;
      hadError = false;
      retryDelayMs = initialRetryDelayMs;
      handlers.onConnectionStateChange?.("connected");
      handlers.onOpen?.(needsResync);
    });

    bindJsonListener<JobProgressEvent>(nextSource, "job.progress", handlers.onJobProgress);
    bindJsonListener<JobCompletedEvent>(nextSource, "job.completed", handlers.onJobCompleted);
    bindJsonListener<JobFailedEvent>(nextSource, "job.failed", handlers.onJobFailed);
    bindJsonListener<WorkerUpdatedEvent>(nextSource, "worker.updated", handlers.onWorkerUpdated);

    nextSource.addEventListener("error", () => {
      if (disposed || source !== nextSource) {
        return;
      }
      hadError = true;
      closeSource();
      handlers.onConnectionStateChange?.("reconnecting");
      const delay = retryDelayMs;
      retryDelayMs = Math.min(maxRetryDelayMs, retryDelayMs * 2);
      clearReconnectTimer();
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, delay);
    });
  };

  connect();

  return () => {
    disposed = true;
    clearReconnectTimer();
    closeSource();
  };
}

export function useHubEvents(
  handlers: Omit<HubEventHandlers, "onConnectionStateChange">,
  options?: SubscribeOptions
): SseConnectionState {
  const [connectionState, setConnectionState] = useState<SseConnectionState>("connecting");
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  const url = options?.url;
  const initialRetryDelayMs = options?.initialRetryDelayMs;
  const maxRetryDelayMs = options?.maxRetryDelayMs;

  useEffect(() => {
    return subscribeToHubEvents(
      {
        onJobProgress: (event) => handlersRef.current.onJobProgress?.(event),
        onJobCompleted: (event) => handlersRef.current.onJobCompleted?.(event),
        onJobFailed: (event) => handlersRef.current.onJobFailed?.(event),
        onWorkerUpdated: (event) => handlersRef.current.onWorkerUpdated?.(event),
        onOpen: (needsResync) => handlersRef.current.onOpen?.(needsResync),
        onConnectionStateChange: setConnectionState,
      },
      { url, initialRetryDelayMs, maxRetryDelayMs }
    );
  }, [url, initialRetryDelayMs, maxRetryDelayMs]);

  return connectionState;
}
