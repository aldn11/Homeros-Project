from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.db.models import Worker
from homeros_hub.main import create_app
from homeros_hub.workers.client import WorkerClient
from homeros_hub.workers.local_runner import LocalWorkerRunner


def _make_mock_transport(
    state_by_url: dict[str, dict[str, Any] | Exception],
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        base_url = f"{request.url.scheme}://{request.url.host}"
        if request.url.port is not None:
            base_url = f"{base_url}:{request.url.port}"

        if request.url.path != "/health":
            return httpx.Response(404, json={"detail": "not found"})

        payload = state_by_url.get(base_url)
        if payload is None:
            raise httpx.ConnectError("Connection refused", request=request)
        if isinstance(payload, Exception):
            raise payload
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def _health_payload(
    *,
    engine: str = "kokoro-onnx",
    device_type: str = "cpu",
    busy: bool = False,
    voices: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "status": "ok",
        "busy": busy,
        "engine": engine,
        "engine_version": "0.1.0",
        "device_type": device_type,
        "sample_rate": 24000,
        "voices": voices
        if voices is not None
        else [
            {
                "id": "af_bella",
                "name": "Bella",
                "lang": "en-us",
                "voice_hash": "hash_bella_v1",
                "is_custom": False,
            }
        ],
    }


def test_register_worker_immediately_probes_health_and_rejects_duplicates(tmp_path: Path) -> None:
    worker_url = "http://10.0.0.10:8880"
    transport = _make_mock_transport(
        {
            worker_url: _health_payload(
                engine="kokoro-onnx",
                device_type="cuda",
                voices=[
                    {
                        "id": "af_bella",
                        "name": "Bella",
                        "lang": "en-us",
                        "voice_hash": "hash_bella_v1",
                        "is_custom": False,
                    },
                    {
                        "id": "custom_narrator",
                        "name": "Custom Narrator",
                        "lang": "en-us",
                        "voice_hash": "hash_custom_1",
                        "is_custom": True,
                    },
                ],
            )
        }
    )

    settings = HubSettings(data_dir=tmp_path, worker_monitor_enabled=False)
    app = create_app(
        settings=settings,
        worker_client=WorkerClient(transport=transport),
    )

    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/workers",
                json={"name": "GPU Workstation", "base_url": f"{worker_url}/"},
            )
            assert res.status_code == 201
            body = res.json()
            assert body["name"] == "GPU Workstation"
            assert body["base_url"] == worker_url
            assert body["is_local"] is False
            assert body["status"] == "online"
            assert body["engine"] == "kokoro-onnx"
            assert body["device_type"] == "cuda"
            assert body["last_seen_at"] is not None
            assert len(body["voices"]) == 2
            assert any(v["is_custom"] for v in body["voices"])

            dup = client.post(
                "/api/v1/workers",
                json={"name": "Duplicate", "base_url": worker_url},
            )
            assert dup.status_code == 409

            listed = client.get("/api/v1/workers")
            assert listed.status_code == 200
            assert len(listed.json()) == 1
    finally:
        app.state.engine.dispose()


def test_worker_monitor_status_transitions_online_busy_offline_online(tmp_path: Path) -> None:
    worker_url = "http://10.0.0.20:8880"
    state_by_url: dict[str, dict[str, Any] | Exception] = {
        worker_url: _health_payload(device_type="rocm", busy=False),
    }
    transport = _make_mock_transport(state_by_url)
    settings = HubSettings(data_dir=tmp_path, worker_monitor_enabled=False)
    app = create_app(
        settings=settings,
        worker_client=WorkerClient(transport=transport),
    )

    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/workers",
                json={"name": "ROCm Box", "base_url": worker_url},
            )
            assert created.status_code == 201
            assert created.json()["status"] == "online"

            # Transition to busy
            state_by_url[worker_url] = _health_payload(device_type="rocm", busy=True)
            asyncio.run(app.state.worker_monitor.poll_once())
            workers = client.get("/api/v1/workers").json()
            assert workers[0]["status"] == "busy"

            # Transition to offline
            state_by_url.pop(worker_url)
            asyncio.run(app.state.worker_monitor.poll_once())
            workers = client.get("/api/v1/workers").json()
            assert workers[0]["status"] == "offline"

            # Recover back to online
            state_by_url[worker_url] = _health_payload(device_type="rocm", busy=False)
            asyncio.run(app.state.worker_monitor.poll_once())
            workers = client.get("/api/v1/workers").json()
            assert workers[0]["status"] == "online"
    finally:
        app.state.engine.dispose()


def test_voice_aggregation_across_two_workers_and_excludes_offline(tmp_path: Path) -> None:
    url_a = "http://10.0.0.31:8880"
    url_b = "http://10.0.0.32:8880"
    url_offline = "http://10.0.0.33:8880"

    state_by_url: dict[str, dict[str, Any] | Exception] = {
        url_a: _health_payload(
            engine="kokoro-onnx",
            device_type="cuda",
            voices=[
                {
                    "id": "af_bella",
                    "name": "Bella",
                    "lang": "en-us",
                    "voice_hash": "hash_shared",
                    "is_custom": False,
                },
                {
                    "id": "custom_hero",
                    "name": "Hero Voice",
                    "lang": "en-us",
                    "voice_hash": "hash_hero_a",
                    "is_custom": True,
                },
            ],
        ),
        url_b: _health_payload(
            engine="kokoro-onnx",
            device_type="cpu",
            voices=[
                {
                    "id": "af_bella",
                    "name": "Bella",
                    "lang": "en-us",
                    "voice_hash": "hash_shared",
                    "is_custom": False,
                },
                {
                    "id": "custom_hero",
                    "name": "Hero Voice",
                    "lang": "en-us",
                    "voice_hash": "hash_hero_b_different",
                    "is_custom": True,
                },
            ],
        ),
    }

    settings = HubSettings(data_dir=tmp_path, worker_monitor_enabled=False)
    app = create_app(
        settings=settings,
        worker_client=WorkerClient(transport=_make_mock_transport(state_by_url)),
    )

    try:
        with TestClient(app) as client:
            w_a = client.post(
                "/api/v1/workers", json={"name": "Worker A", "base_url": url_a}
            ).json()
            w_b = client.post(
                "/api/v1/workers", json={"name": "Worker B", "base_url": url_b}
            ).json()
            w_off = client.post(
                "/api/v1/workers", json={"name": "Offline Worker", "base_url": url_offline}
            ).json()
            assert w_off["status"] == "offline"

            voices_res = client.get("/api/v1/voices")
            assert voices_res.status_code == 200
            voices = voices_res.json()

            # 1 shared af_bella + 2 distinct custom_hero hashes
            assert len(voices) == 3

            bella = next(v for v in voices if v["voice_id"] == "af_bella")
            assert set(bella["worker_ids"]) == {w_a["id"], w_b["id"]}
            assert bella["worker_count"] == 2
            assert bella["is_custom"] is False

            hero_a = next(v for v in voices if v["voice_hash"] == "hash_hero_a")
            assert hero_a["worker_ids"] == [w_a["id"]]
            assert hero_a["is_custom"] is True

            hero_b = next(v for v in voices if v["voice_hash"] == "hash_hero_b_different")
            assert hero_b["worker_ids"] == [w_b["id"]]
            assert hero_b["is_custom"] is True

            # Take Worker B offline and verify it disappears from voice aggregation
            state_by_url.pop(url_b)
            asyncio.run(app.state.worker_monitor.poll_once())

            voices_after = client.get("/api/v1/voices").json()
            bella_after = next(v for v in voices_after if v["voice_id"] == "af_bella")
            assert bella_after["worker_ids"] == [w_a["id"]]
            assert all(v["voice_hash"] != "hash_hero_b_different" for v in voices_after)
    finally:
        app.state.engine.dispose()


def test_delete_remote_worker_allowed_but_active_local_worker_blocked(tmp_path: Path) -> None:
    remote_url = "http://10.0.0.40:8880"
    local_url = "http://127.0.0.1:8880"
    transport = _make_mock_transport(
        {
            remote_url: _health_payload(device_type="cpu"),
            local_url: _health_payload(device_type="cpu"),
        }
    )

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        local_worker_enabled=False,
    )
    app = create_app(
        settings=settings,
        worker_client=WorkerClient(transport=transport),
    )

    try:
        # Insert an active local worker record directly
        with app.state.session_factory() as session:
            local_worker = Worker(
                name="Local Worker",
                base_url=local_url,
                is_local=True,
                status="online",
                engine="kokoro-onnx",
                device_type="cpu",
            )
            session.add(local_worker)
            session.commit()
            local_worker_id = local_worker.id

        with TestClient(app) as client:
            remote = client.post(
                "/api/v1/workers",
                json={"name": "Remote Node", "base_url": remote_url},
            ).json()

            # Deleting active local worker must be blocked with 409
            blocked = client.delete(f"/api/v1/workers/{local_worker_id}")
            assert blocked.status_code == 409

            # Deleting remote worker succeeds
            deleted = client.delete(f"/api/v1/workers/{remote['id']}")
            assert deleted.status_code == 204

            # Deleting unknown worker returns 404
            missing = client.delete(f"/api/v1/workers/{remote['id']}")
            assert missing.status_code == 404
    finally:
        app.state.engine.dispose()


def test_local_worker_runner_registers_and_manages_subprocess(tmp_path: Path) -> None:
    spawned: dict[str, Any] = {}

    class FakeProcess:
        def __init__(self) -> None:
            self.terminated = False
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.returncode = -9

    fake_proc = FakeProcess()

    def fake_popen(cmd: list[str], *, env: dict[str, str], **kwargs: Any) -> FakeProcess:
        spawned["cmd"] = cmd
        spawned["env"] = env
        return fake_proc

    settings = HubSettings(data_dir=tmp_path, worker_monitor_enabled=False)
    app = create_app(settings=settings)
    try:
        runner = LocalWorkerRunner(
            host="127.0.0.1",
            port=8899,
            name="Local Runner",
            engine="mock",
            popen_factory=fake_popen,
        )
        worker_id = runner.start(app.state.session_factory)
        assert runner.is_running is True
        assert "uvicorn" in spawned["cmd"]
        assert "8899" in spawned["cmd"]
        assert spawned["env"]["HOMEROS_WORKER_ENGINE"] == "mock"

        with app.state.session_factory() as session:
            worker = session.get(Worker, worker_id)
            assert worker is not None
            assert worker.is_local is True
            assert worker.base_url == "http://127.0.0.1:8899"

        runner.stop()
        assert fake_proc.terminated is True
        assert runner.is_running is False
    finally:
        app.state.engine.dispose()
