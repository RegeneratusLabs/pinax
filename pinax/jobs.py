"""Install jobs: a small thread-safe record the web API can poll."""
from __future__ import annotations

import threading
import time
import uuid

MAX_LOG = 400


class Job:
    def __init__(self, pack_id: str, kind: str = "install"):
        self.id = "job-" + uuid.uuid4().hex[:12]
        self.pack_id = pack_id
        self.kind = kind
        self._lock = threading.RLock()
        self.state = "running"  # running | succeeded | failed
        self.phase = "starting"
        self.message = ""
        self.error = None
        self.log: list[str] = []
        self.artifacts: dict[str, dict] = {}
        self.started_at = time.time()
        self.finished_at = None

    def update(self, **fields) -> None:
        with self._lock:
            for key, value in fields.items():
                setattr(self, key, value)

    def log_line(self, line: str) -> None:
        text = " ".join(str(line).split())
        if not text:
            return
        with self._lock:
            self.log.append(text[:500])
            if len(self.log) > MAX_LOG:
                del self.log[:-MAX_LOG]
            self.message = text[:240]

    def artifact_progress(self, artifact_id: str, done: int, total: int) -> None:
        with self._lock:
            self.artifacts[artifact_id] = {"downloaded": int(done), "total": int(total or done)}

    def finish(self, state: str, **fields) -> None:
        with self._lock:
            self.state = state
            self.finished_at = time.time()
            for key, value in fields.items():
                setattr(self, key, value)

    def progress(self) -> float | None:
        with self._lock:
            total = sum(a["total"] for a in self.artifacts.values())
            done = sum(a["downloaded"] for a in self.artifacts.values())
        return round(min(1.0, done / total), 4) if total else None

    def snapshot(self, log_tail: int = 120) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "pack_id": self.pack_id,
                "kind": self.kind,
                "state": self.state,
                "phase": self.phase,
                "message": self.message,
                "error": self.error,
                "progress": self.progress(),
                "artifacts": [dict(v, id=k) for k, v in self.artifacts.items()],
                "log": list(self.log[-log_tail:]),
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }


class JobManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._latest: dict[str, str] = {}

    def create(self, pack_id: str, kind: str = "install") -> Job:
        job = Job(pack_id, kind)
        with self._lock:
            self._jobs[job.id] = job
            self._latest[pack_id] = job.id
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def latest_for(self, pack_id: str) -> Job | None:
        with self._lock:
            job_id = self._latest.get(pack_id)
            return self._jobs.get(job_id) if job_id else None
