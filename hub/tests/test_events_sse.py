from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from conftest import make_hub_app, make_mock_worker_client

from homeros_hub.workers.client import WorkerClient, WorkerSynthesisError


async def _collect_sse_events(
    app: Any,
    *,
    stop_predicate,
    timeout_seconds: float = 15.0,
) -> list[tuple[str, dict[str, Any]]]:
    """Subscribe to GET /api/v1/events over in-process ASGI and stream parsed SSE events."""
    events: list[tuple[str, dict[str, Any]]] = []
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    disconnect_event = asyncio.Event()
    response_meta: dict[str, Any] = {}
    headers_received = asyncio.Event()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/events",
        "raw_path": b"/api/v1/events",
        "query_string": b"",
        "headers": [(b"accept", b"text/event-stream")],
        "client": ("127.0.0.1", 0),
        "server": ("hub.local", 80),
    }

    async def receive() -> dict[str, Any]:
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        msg_type = message["type"]
        if msg_type == "http.response.start":
            response_meta["status"] = message["status"]
            response_meta["headers"] = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
            headers_received.set()
        elif msg_type == "http.response.body":
            body = message.get("body", b"")
            if body:
                await chunks.put(body)
            if not message.get("more_body", False):
                await chunks.put(None)

    asgi_task = asyncio.create_task(app(scope, receive, send))

    async def _stream() -> None:
        await headers_received.wait()
        assert response_meta["status"] == 200
        assert response_meta["headers"]["content-type"].startswith("text/event-stream")

        buffer = ""
        event_name: str | None = None
        data_lines: list[str] = []

        while True:
            chunk = await chunks.get()
            if chunk is None:
                break
            buffer += chunk.decode("utf-8")
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.rstrip("\r")
                if line.startswith(":"):
                    continue
                if line == "":
                    if event_name is not None and data_lines:
                        payload = json.loads("\n".join(data_lines))
                        events.append((event_name, payload))
                        if stop_predicate(event_name, payload, events):
                            return
                    event_name = None
                    data_lines = []
                    continue
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())

    try:
        await asyncio.wait_for(_stream(), timeout=timeout_seconds)
    finally:
        disconnect_event.set()
        asgi_task.cancel()
        try:
            await asgi_task
        except asyncio.CancelledError:
            pass

    return events


def test_sse_emits_ordered_job_progress_and_completed_events(tmp_path: Path) -> None:
    worker_client = make_mock_worker_client()
    app = make_hub_app(
        tmp_path,
        worker_client=worker_client,
        dispatcher_enabled=True,
        worker_monitor_enabled=False,
        dispatcher_poll_interval_seconds=0.05,
    )

    markdown_content = (
        b"# Chapter One: Departure\n\n"
        b"The bronze-prowed vessel slid cleanly into the morning tide. "
        b"Every rower took his bench and watched the shoreline recede.\n\n"
        b"## Chapter Two: Open Sea\n\n"
        b"A warm breeze carried them past the rocky headland toward open water. "
        b"The navigator checked the stars and logged the distance.\n"
    )

    async def _run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://hub.local"
            ) as client:
                reg = await client.post(
                    "/api/v1/workers",
                    json={"name": "Mock Local Node", "base_url": "http://mock-worker.local:8880"},
                )
                assert reg.status_code == 201
                worker_data = reg.json()

                voices_res = await client.get("/api/v1/voices")
                assert voices_res.status_code == 200
                voice = voices_res.json()[0]

                job_id_holder: dict[str, str] = {}

                def _stop_on_completed(
                    event_name: str,
                    payload: dict[str, Any],
                    _events: list[tuple[str, dict[str, Any]]],
                ) -> bool:
                    target_id = job_id_holder.get("job_id")
                    return (
                        event_name == "job.completed"
                        and target_id is not None
                        and payload.get("job_id") == target_id
                    )

                stream_task = asyncio.create_task(
                    _collect_sse_events(app, stop_predicate=_stop_on_completed)
                )
                # Let SSE subscriber connect before creating the job
                await asyncio.sleep(0.1)

                create_res = await client.post(
                    "/api/v1/jobs",
                    files={"file": ("voyage.md", markdown_content, "text/markdown")},
                    data={
                        "title": "Voyage Notes",
                        "category": "books",
                        "engine": voice["engine"],
                        "voice_id": voice["voice_id"],
                        "voice_hash": voice["voice_hash"],
                        "execution_mode": "dedicated",
                        "target_worker_id": worker_data["id"],
                    },
                )
                assert create_res.status_code == 201
                created_job = create_res.json()
                job_id = created_job["id"]
                job_id_holder["job_id"] = job_id

                # GET /api/v1/jobs exposes consistent progress fields
                jobs_res = await client.get("/api/v1/jobs")
                assert jobs_res.status_code == 200
                listed = next(item for item in jobs_res.json() if item["id"] == job_id)
                assert "current_chapter_index" in listed
                assert "current_chapter_percent" in listed
                assert "active_worker_names" in listed
                assert isinstance(listed["active_worker_names"], list)

                events = await stream_task

                job_events = [
                    (name, payload) for name, payload in events if payload.get("job_id") == job_id
                ]
                progress_events = [
                    payload for name, payload in job_events if name == "job.progress"
                ]
                completed_events = [
                    payload for name, payload in job_events if name == "job.completed"
                ]
                worker_events = [
                    payload
                    for name, payload in events
                    if name == "worker.updated" and payload.get("worker_id") == worker_data["id"]
                ]

                assert len(progress_events) >= 2
                assert len(completed_events) == 1

                # Completed event must arrive after progress events
                last_progress_idx = max(
                    idx for idx, (name, _) in enumerate(job_events) if name == "job.progress"
                )
                completed_idx = next(
                    idx for idx, (name, _) in enumerate(job_events) if name == "job.completed"
                )
                assert completed_idx > last_progress_idx

                # Verify required payload keys and monotonic progress
                completed_counts: list[int] = []
                for payload in progress_events:
                    for key in (
                        "job_id",
                        "status",
                        "completed_chunks",
                        "total_chunks",
                        "current_chapter_index",
                        "current_chapter_percent",
                        "active_workers",
                    ):
                        assert key in payload
                    completed_counts.append(int(payload["completed_chunks"]))

                assert completed_counts == sorted(completed_counts)
                assert completed_counts[-1] == created_job["total_chunks"]

                # Worker status transitions emitted via worker.updated
                assert len(worker_events) >= 1
                for w_event in worker_events:
                    assert set(w_event.keys()) >= {"worker_id", "status", "device_type"}

                # Final GET /api/v1/jobs matches completed SSE state
                final_jobs = (await client.get("/api/v1/jobs")).json()
                final_job = next(item for item in final_jobs if item["id"] == job_id)
                assert final_job["status"] == "completed"
                assert final_job["current_chapter_index"] == 2
                assert final_job["current_chapter_percent"] == 100.0
                assert final_job["active_worker_names"] == []

    try:
        asyncio.run(_run())
    finally:
        app.state.engine.dispose()


def test_sse_emits_cancel_retry_fail_and_monitor_worker_updates(tmp_path: Path) -> None:
    base_worker_client = make_mock_worker_client()

    class FailingSynthesisClient(WorkerClient):
        def __init__(self) -> None:
            super().__init__(transport=base_worker_client._transport)

        async def synthesize(self, *args, **kwargs):
            raise WorkerSynthesisError("Simulated non-retryable failure", retryable=False)

    failing_client = FailingSynthesisClient()
    app = make_hub_app(
        tmp_path,
        worker_client=failing_client,
        dispatcher_enabled=False,
        worker_monitor_enabled=False,
    )

    async def _run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://hub.local"
            ) as client:
                reg = await client.post(
                    "/api/v1/workers",
                    json={"name": "Failing Node", "base_url": "http://failing-worker.local:8880"},
                )
                assert reg.status_code == 201
                worker_id = reg.json()["id"]
                voice = (await client.get("/api/v1/voices")).json()[0]

                create_res = await client.post(
                    "/api/v1/jobs",
                    files={"file": ("short.txt", b"Hello from Homeros SSE test.", "text/plain")},
                    data={
                        "title": "Short Test",
                        "category": "articles",
                        "engine": voice["engine"],
                        "voice_id": voice["voice_id"],
                        "voice_hash": voice["voice_hash"],
                        "execution_mode": "dedicated",
                        "target_worker_id": worker_id,
                    },
                )
                assert create_res.status_code == 201
                job_id = create_res.json()["id"]

                collected: list[tuple[str, dict[str, Any]]] = []

                def _stop_on_failed(
                    event_name: str,
                    payload: dict[str, Any],
                    _events: list[tuple[str, dict[str, Any]]],
                ) -> bool:
                    return event_name == "job.failed" and payload.get("job_id") == job_id

                stream_task = asyncio.create_task(
                    _collect_sse_events(app, stop_predicate=_stop_on_failed)
                )
                await asyncio.sleep(0.1)

                # Cancel -> emits job.progress (cancelled)
                cancel_res = await client.post(f"/api/v1/jobs/{job_id}/cancel")
                assert cancel_res.status_code == 200
                assert cancel_res.json()["status"] == "cancelled"

                # Retry -> emits job.progress (queued)
                retry_res = await client.post(f"/api/v1/jobs/{job_id}/retry")
                assert retry_res.status_code == 200
                assert retry_res.json()["status"] == "queued"

                # Dispatch one pass -> FailingSynthesisClient fails chunk & job -> emits job.failed
                did_work = await app.state.dispatcher.dispatch_once()
                assert did_work is True

                collected = await stream_task

                statuses = [
                    payload["status"]
                    for name, payload in collected
                    if name == "job.progress" and payload.get("job_id") == job_id
                ]
                assert "cancelled" in statuses
                assert "queued" in statuses

                failed_events = [
                    payload
                    for name, payload in collected
                    if name == "job.failed" and payload.get("job_id") == job_id
                ]
                assert len(failed_events) == 1
                assert failed_events[0]["status"] == "failed"
                assert failed_events[0].get("error_message")

                # WorkerMonitor probe emits worker.updated when worker goes offline
                async def _offline_probe(_base_url: str):
                    from homeros_hub.workers.client import WorkerProbeError

                    raise WorkerProbeError("unreachable")

                failing_client.probe_health = _offline_probe  # type: ignore[method-assign]

                monitor_stream = asyncio.create_task(
                    _collect_sse_events(
                        app,
                        stop_predicate=lambda name, payload, _: (
                            name == "worker.updated"
                            and payload.get("worker_id") == worker_id
                            and payload.get("status") == "offline"
                        ),
                    )
                )
                await asyncio.sleep(0.1)
                await app.state.worker_monitor.probe_and_update_worker(worker_id)
                monitor_events = await monitor_stream
                assert any(
                    name == "worker.updated"
                    and payload["worker_id"] == worker_id
                    and payload["status"] == "offline"
                    and "device_type" in payload
                    for name, payload in monitor_events
                )

    try:
        asyncio.run(_run())
    finally:
        app.state.engine.dispose()
