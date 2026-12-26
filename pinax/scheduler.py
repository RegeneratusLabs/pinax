"""The single model slot.

On a constrained machine only one model bundle may be loaded at a time. Every
model-using unit of work goes through this slot: case stages, briefings and
interactive readers. Model jobs run on one worker thread in FIFO order. An
interactive reader holds the slot until it is stopped; a queued model job
evicts an idle reader before it starts.
"""
from __future__ import annotations

import threading
import time
from collections import deque


class SlotBusy(RuntimeError):
    """The model slot is held by another job or reader."""

    def __init__(self, message: str, snapshot: dict | None = None):
        super().__init__(message)
        self.snapshot = snapshot or {}


class ModelSlot:
    def __init__(self, evict=None):
        """``evict(owner)`` stops an interactive reader that holds the slot."""
        self._evict = evict
        self._cond = threading.Condition()
        self._queue: deque = deque()
        self._current: dict | None = None
        self._interactive: str | None = None
        self._stop = False
        self._worker = threading.Thread(target=self._run, name="pinax-model-slot", daemon=True)
        self._worker.start()

    # -- public state -----------------------------------------------------
    @staticmethod
    def _public(obj: dict | None) -> dict | None:
        if not obj:
            return None
        return {key: value for key, value in obj.items() if key != "job"}

    def snapshot(self) -> dict:
        with self._cond:
            current = self._public(self._current)
            queue = [{"job_id": item["job_id"], "kind": item["kind"], "label": item["label"]}
                     for item in self._queue]
        return {
            "busy": current is not None,
            "current": current,
            "queue": queue,
            "queued": len(queue),
            "interactive": bool(current and current.get("kind") == "reader"),
        }

    # -- jobs -------------------------------------------------------------
    def submit(self, job, fn, label: str = "") -> dict:
        """Queue ``job``; ``fn(job)`` runs on the model worker thread."""
        with self._cond:
            self._queue.append({
                "job_id": job.id,
                "kind": job.kind,
                "label": label or job.kind,
                "fn": fn,
                "job": job,
                "submitted_at": time.time(),
            })
            self._cond.notify_all()
        return job.snapshot(log_tail=0)

    def cancel(self, job_id: str) -> bool:
        with self._cond:
            for i, item in enumerate(self._queue):
                if item["job_id"] == job_id:
                    del self._queue[i]
                    item["job"].finish("failed", phase="cancelled", error="cancelled before start")
                    return True
            if self._current and self._current.get("owner") == job_id:
                if self._current.get("kind") == "reader":
                    return False
                job = self._current.get("job")
                if job is not None:
                    job.cancel_requested = True
                return True
        return False

    # -- interactive readers ---------------------------------------------
    def acquire_interactive(self, owner: str, label: str = "") -> None:
        with self._cond:
            if self._current is not None or self._queue:
                snap = self._snapshot_locked()
                holder = (self._current or {}).get("label") or "a model job"
                raise SlotBusy(f"the model slot is busy ({holder}); stop it or wait", snap)
            self._current = {
                "kind": "reader",
                "owner": owner,
                "label": label or f"reader {owner}",
                "started_at": time.time(),
            }
            self._interactive = owner
            self._cond.notify_all()

    def release_interactive(self, owner: str) -> None:
        with self._cond:
            if self._current and self._current.get("kind") == "reader" and self._current.get("owner") == owner:
                self._current = None
                self._interactive = None
                self._cond.notify_all()

    def _snapshot_locked(self) -> dict:
        current = self._public(self._current)
        queue = [{"job_id": i["job_id"], "kind": i["kind"], "label": i["label"]} for i in self._queue]
        return {"busy": current is not None, "current": current, "queue": queue, "queued": len(queue),
                "interactive": bool(current and current.get("kind") == "reader")}

    # -- worker -----------------------------------------------------------
    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                item = self._queue.popleft()
                job = item["job"]
                self._current = {
                    "kind": "job",
                    "owner": job.id,
                    "label": item["label"],
                    "job_kind": job.kind,
                    "started_at": time.time(),
                    "job": job,
                }
                reader = self._interactive
                self._interactive = None
                self._cond.notify_all()
            try:
                if reader and self._evict:
                    # A queued model job gets the slot; an idle reader is stopped.
                    self._evict(reader)
                item["fn"](job)
                if job.state == "running":
                    job.finish("succeeded", phase="done")
            except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
                if job.state == "running":
                    job.finish("failed", phase="error", error=str(exc) or type(exc).__name__)
            finally:
                with self._cond:
                    self._current = None
                    self._cond.notify_all()

    def shutdown(self) -> None:
        with self._cond:
            self._stop = True
            for item in self._queue:
                item["job"].finish("failed", phase="cancelled", error="hub is shutting down")
            self._queue.clear()
            self._cond.notify_all()
