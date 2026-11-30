from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from homeros_hub.db.models import Worker


class SubprocessLike(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def kill(self) -> None: ...


class LocalWorkerRunner:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8880,
        name: str = "Local Worker",
        engine: str = "kokoro-onnx",
        command: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        popen_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.name = name
        self.engine = engine
        self._command = command
        self._extra_env = extra_env or {}
        self._popen_factory = popen_factory or subprocess.Popen
        self._process: SubprocessLike | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def ensure_registered(self, session_factory: sessionmaker[Session]) -> str:
        with session_factory() as session:
            existing = session.scalar(select(Worker).where(Worker.base_url == self.base_url))
            if existing is not None:
                existing.is_local = True
                existing.name = self.name
                session.commit()
                return existing.id

            worker = Worker(
                name=self.name,
                base_url=self.base_url,
                is_local=True,
                status="offline",
            )
            session.add(worker)
            session.commit()
            return worker.id

    def start(self, session_factory: sessionmaker[Session]) -> str:
        worker_id = self.ensure_registered(session_factory)
        if self.is_running:
            return worker_id

        cmd = self._command or [
            sys.executable,
            "-m",
            "uvicorn",
            "homeros_worker.main:app",
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        env = dict(os.environ)
        env["HOMEROS_WORKER_ENGINE"] = self.engine
        env.update(self._extra_env)

        self._process = self._popen_factory(cmd, env=env)
        return worker_id

    def stop(self, timeout_seconds: float = 5.0) -> None:
        if self._process is None:
            return
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=timeout_seconds)
        self._process = None
