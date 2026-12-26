"""Start, health-check and stop the processes a capability declares.

The hub only stops what it started; a server that was already running is
adopted (reported as active) and left alone. Each process is spawned in its
own session, so a capability's own children - Phyllomancy starts its
llama-server itself - are stopped with it.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Managed:
    name: str
    proc: subprocess.Popen | None
    external: bool
    owned: bool
    log_path: Path
    pgid: int | None = None


def health(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= response.status < 300
    except Exception:  # noqa: BLE001 - any failure means "not healthy yet"
        return False


def body_contains(url: str, needle: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read(1 << 20).decode("utf-8", "replace")
        return needle.lower() in body.lower()
    except Exception:  # noqa: BLE001
        return False


def spec_healthy(spec: dict) -> bool:
    """A process is healthy when its health URL and every verify check pass.

    ``verify`` is how a pack distinguishes "something answers on this port"
    from "the right model answers on this port".
    """
    checked = False
    if spec.get("health"):
        checked = True
        if not health(spec["health"]):
            return False
    for check in spec.get("verify") or []:
        checked = True
        if not body_contains(check["url"], check["contains"]):
            return False
    return checked


class Supervisor:
    def __init__(self, log_dir: Path):
        self.log_dir = Path(log_dir)
        self._lock = threading.RLock()
        self._locks: dict[str, threading.Lock] = {}
        self._managed: dict[str, list[Managed]] = {}

    def _pack_lock(self, pack_id: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(pack_id, threading.Lock())

    def status(self, pack_id: str, processes: list[dict]) -> list[dict]:
        with self._lock:
            managed = {m.name: m for m in self._managed.get(pack_id, [])}
        out = []
        for spec in processes:
            m = managed.get(spec["name"])
            log = str(m.log_path.relative_to(self.log_dir)) if m else None
            checked = bool(spec.get("health") or spec.get("verify"))
            if m is None or (m.external and m.proc is None):
                up = spec_healthy(spec) if checked else False
                out.append({
                    "name": spec["name"],
                    "running": up,
                    "healthy": up,
                    "pid": None,
                    "owned": False,
                    "external": up,
                    "log": log,
                })
                continue
            running = m.proc.poll() is None
            out.append({
                "name": spec["name"],
                "running": running,
                "healthy": spec_healthy(spec) if checked else running,
                "pid": m.proc.pid if running else None,
                "owned": m.owned,
                "external": m.external,
                "log": log,
            })
        return out

    def _current_up(self, current: list[Managed], processes: list[dict]) -> bool:
        by_name = {m.name: m for m in current}
        if len(by_name) != len(current) or {p["name"] for p in processes} != set(by_name):
            return False
        for spec in processes:
            m = by_name[spec["name"]]
            if spec.get("health") or spec.get("verify"):
                if not spec_healthy(spec):
                    return False
            elif m.proc is None or m.proc.poll() is not None:
                return False
        return True

    def _terminate_group(self, m: Managed) -> None:
        proc = m.proc
        if proc is None or proc.poll() is not None:
            return
        if m.pgid is not None and hasattr(os, "killpg"):
            try:
                os.killpg(m.pgid, signal.SIGTERM)
            except ProcessLookupError:
                return
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if m.pgid is not None and hasattr(os, "killpg"):
                try:
                    os.killpg(m.pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    @staticmethod
    def _tail(path: Path, lines: int = 12) -> str:
        try:
            text = Path(path).read_text(errors="replace").splitlines()
        except OSError:
            return ""
        return "\n".join(text[-lines:])

    def start(self, pack_id: str, processes: list[dict], engine: Path) -> dict:
        lock = self._pack_lock(pack_id)
        with lock:
            with self._lock:
                current = list(self._managed.get(pack_id, []))
            if current:
                if self._current_up(current, processes):
                    return {"ok": True, "processes": self.status(pack_id, processes)}
                for m in current:
                    self._terminate_group(m)
                with self._lock:
                    self._managed.pop(pack_id, None)

            managed: list[Managed] = []
            started: list[Managed] = []
            try:
                for spec in processes:
                    name = spec["name"]
                    checked = bool(spec.get("health") or spec.get("verify"))
                    if checked and spec_healthy(spec):
                        managed.append(Managed(
                            name=name, proc=None, external=True, owned=False,
                            log_path=self.log_dir / pack_id / f"{name}.log",
                        ))
                        continue
                    log_path = self.log_dir / pack_id / f"{name}.log"
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    with log_path.open("ab") as log:
                        log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {pack_id}/{name} ---\n".encode())
                        log.flush()
                        proc = subprocess.Popen(
                            spec["argv"],
                            cwd=str(engine),
                            env={**os.environ, **spec.get("env", {})},
                            stdin=subprocess.DEVNULL,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            start_new_session=True,
                        )
                    pgid = None
                    if hasattr(os, "getpgid"):
                        try:
                            pgid = os.getpgid(proc.pid)
                        except ProcessLookupError:
                            pgid = None
                    m = Managed(name=name, proc=proc, external=False, owned=True,
                                log_path=log_path, pgid=pgid)
                    managed.append(m)
                    started.append(m)

                    if checked:
                        deadline = time.time() + float(spec["timeout_s"])
                        while time.time() < deadline:
                            if proc.poll() is not None:
                                raise RuntimeError(
                                    f"{name} exited with code {proc.returncode}. "
                                    f"Last output:\n{self._tail(log_path)}"
                                )
                            if spec_healthy(spec):
                                break
                            time.sleep(0.5)
                        else:
                            raise RuntimeError(
                                f"{name} did not become healthy within "
                                f"{int(spec['timeout_s'])}s. Last output:\n{self._tail(log_path)}"
                            )
            except Exception as exc:  # noqa: BLE001 - reported to the caller with the log tail
                for m in started:
                    self._terminate_group(m)
                return {"ok": False, "error": str(exc), "processes": []}

            with self._lock:
                self._managed[pack_id] = managed
            return {"ok": True, "processes": self.status(pack_id, processes)}

    def stop(self, pack_id: str) -> dict:
        lock = self._pack_lock(pack_id)
        with lock:
            with self._lock:
                managed = self._managed.pop(pack_id, [])
            stopped = []
            external_left_running = False
            for m in managed:
                if m.owned:
                    self._terminate_group(m)
                    stopped.append(m.name)
                elif m.external:
                    external_left_running = True
            return {"ok": True, "stopped": stopped, "external_left_running": external_left_running}

    def shutdown(self) -> None:
        with self._lock:
            ids = list(self._managed)
        for pack_id in ids:
            self.stop(pack_id)
