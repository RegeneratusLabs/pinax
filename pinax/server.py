"""The Pinax HTTP app: capability packs, model downloads and activation.

Stdlib only, bound to localhost by default. The API is deliberately small so
a future mobile shell can call it unchanged: list capabilities, install one,
activate it, poll the job.
"""
from __future__ import annotations

import argparse
import atexit
import json
import mimetypes
import os
import signal
import subprocess
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

mimetypes.add_type("font/woff2", ".woff2")

from . import __version__
from .agents import AgentError, load_agents
from .artifacts import ArtifactError, download, safe_join, verify_artifact
from .briefing_job import run_briefing
from .briefings import BriefingStore
from .cases import CaseError, CaseNotFound, CaseStore
from .evaluation_job import run_evaluation
from .evaluations import EvaluationError, EvaluationStore, validate_target
from .jobs import JobManager
from .models import (
    ModelError, load_models, model_availability, model_candidates, parse_remote_roles,
    resolve_model, select_model_detail,
)
from .packs import PackError, expand_argv, load_packs, resolve_pack
from .pipeline import BundleError, plan_stages, run_case
from .reports import ReportConflict, ReportError, ReportStore
from .scheduler import ModelSlot, SlotBusy
from .supervisor import Supervisor
from .util import parse_time

MAX_BODY = 1 << 20
TRUSTED_HOSTS_ENV = "PINAX_TRUSTED_HOSTS"


def parse_trusted_hosts(env: dict | None = None) -> set[str]:
    """Exact Host header values explicitly trusted behind a local proxy.

    Used only for loopback-bound servers (for example Tailscale Serve), which
    otherwise accept only loopback Host names for mutating requests. Each entry
    is compared lowercase against the Host header and must include the port
    the browser uses (``host:port``). Never a wildcard or a scheme.
    """
    environment = os.environ if env is None else env
    raw = environment.get(TRUSTED_HOSTS_ENV) or ""
    if not isinstance(raw, str):
        return set()
    hosts: set[str] = set()
    for part in raw.split(","):
        value = part.strip().lower()
        if not value or "/" in value or "://" in value or any(ch.isspace() for ch in value):
            continue
        hosts.add(value)
    return hosts


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class App:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.packs: dict[str, dict] = {p["id"]: p for p in load_packs(self.root / "packs")}
        self.jobs = JobManager()
        self.supervisor = Supervisor(self.root / "data" / "logs")
        self.started = time.time()
        self._install_lock = threading.Lock()
        # path -> (mtime_ns, size, sha256) of a hash we have already checked.
        self._verified: dict[str, tuple[int, int, str]] = {}
        models_dir = self.root / "models"
        self.models: dict[str, dict] = (
            {m["id"]: m for m in load_models(models_dir)} if models_dir.is_dir() else {}
        )
        agents_dir = self.root / "agents"
        pack_ids = set(self.packs)
        self.agents: dict[str, dict] = (
            {a["id"]: a for a in load_agents(agents_dir, pack_ids)} if agents_dir.is_dir() else {}
        )
        self.reports = ReportStore(self.root)
        self.cases = CaseStore(self.root)
        self.briefings = BriefingStore(self.root)
        self.evaluations = EvaluationStore(self.root)
        self._curator_override = os.environ.get("PINAX_CURATOR_MODEL")
        self._evaluator_override = os.environ.get("PINAX_EVALUATOR_MODEL")
        self.curator_detail = self.selection_for_role("curator")
        self.evaluator_detail = self.selection_for_role("evaluator")
        self.curator_model_id = self.curator_detail["model_id"]
        self.curator_selection = self.curator_detail["selection"]
        self.evaluator_model_id = self.evaluator_detail["model_id"]
        self.evaluator_selection = self.evaluator_detail["selection"]
        # When nothing is selected yet, show the best actionable candidate so
        # the Agents view can offer an install or name the missing key/policy.
        self.curator_display_id = self._display_candidate("curator", self.curator_detail)
        self.evaluator_display_id = self._display_candidate("evaluator", self.evaluator_detail)
        self._interactive_pack: str | None = None
        self._model_install_lock = threading.Lock()
        self._bundle_lock = threading.RLock()
        self.slot = ModelSlot(evict=self._evict_reader)

    def shutdown(self) -> None:
        self.slot.shutdown()
        self.supervisor.shutdown()

    def selection_for_role(self, role: str, env: dict | None = None) -> dict:
        """Fresh role selection (also used by evaluation jobs at job time)."""
        environment = os.environ if env is None else env
        override = None
        if role == "curator":
            override = environment.get("PINAX_CURATOR_MODEL")
        elif role == "evaluator":
            override = environment.get("PINAX_EVALUATOR_MODEL")
        return select_model_detail(self.models, self.root, role=role, override=override,
                                   env=environment)

    def _display_candidate(self, role: str, detail: dict) -> str | None:
        if detail.get("model_id"):
            return detail["model_id"]
        override = detail.get("override") or {}
        if override.get("rejected"):
            return None
        candidates = model_candidates(self.models, role)
        installable = [m for m in candidates if m.get("provider") is None]
        display = (installable or candidates or [None])[0]
        return display["id"] if display else None

    # -- agents -----------------------------------------------------------
    def reload_agents(self) -> dict:
        try:
            loaded = load_agents(self.root / "agents", set(self.packs)) if (self.root / "agents").is_dir() else []
        except (AgentError, OSError) as exc:
            raise ApiError(400, str(exc)) from exc
        self.agents = {a["id"]: a for a in loaded}
        return {"agents": len(self.agents)}

    @staticmethod
    def _stale_hours() -> float:
        try:
            return float(os.environ.get("PINAX_STALE_HOURS", "72"))
        except ValueError:
            return 72.0

    def agent_view(self, agent: dict) -> dict:
        from datetime import datetime, timezone
        aid = agent["id"]
        latest = self.reports.list(agent=aid, limit=1)
        report_items = self.reports.all()
        count = sum(1 for r in report_items if r["agent"] == aid)
        last_report = latest[0] if latest else None
        last_dt = parse_time(last_report["received_at"]) if last_report else None
        stale_hours = self._stale_hours()
        if last_dt is None:
            status = "never"
        else:
            age_h = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
            status = "stale" if age_h > stale_hours else "reporting"
        feedback = self.briefings.feedback_for(aid, limit=1)
        return {
            **agent,
            "report_count": count,
            "last_report": last_report,
            "latest_feedback": feedback[0] if feedback else None,
            "status": status,
            "stale_hours": stale_hours,
        }

    def agent_views(self) -> list[dict]:
        return [self.agent_view(self.agents[aid]) for aid in sorted(self.agents)]

    def agent_detail(self, agent_id: str) -> dict:
        agent = self.agents.get(agent_id)
        if agent is None:
            raise ApiError(404, f"no agent called {agent_id!r}")
        return self.agent_view(agent)

    def agent_feedback(self, agent_id: str) -> list[dict]:
        if agent_id not in self.agents:
            raise ApiError(404, f"no agent called {agent_id!r}")
        return self.briefings.feedback_for(agent_id)

    # -- reports ----------------------------------------------------------
    def submit_report(self, agent_id: str, payload: dict) -> dict:
        if agent_id not in self.agents:
            raise ApiError(404, f"no agent called {agent_id!r}")
        try:
            report, duplicate = self.reports.add(agent_id, payload)
        except ReportConflict as exc:
            raise ApiError(409, str(exc)) from exc
        except ReportError as exc:
            raise ApiError(400, str(exc)) from exc
        return {"id": report["id"], "received_at": report["received_at"], "duplicate": duplicate}

    def report_list(self, query: dict) -> list[dict]:
        def one(name):
            values = query.get(name) or []
            return values[0] if values else None
        try:
            limit = int(one("limit") or 100)
        except ValueError as exc:
            raise ApiError(400, "limit must be an integer") from exc
        limit = max(1, min(limit, 500))
        try:
            return self.reports.list(agent=one("agent"), kind=one("kind"), since=one("since"),
                                     until=one("until"), limit=limit)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, f"bad report query: {exc}") from exc

    def report_detail(self, report_id: str) -> dict:
        report = self.reports.get(report_id)
        if report is None:
            raise ApiError(404, f"no report called {report_id!r}")
        return report

    def agent_reports(self, agent_id: str, query: dict) -> list[dict]:
        if agent_id not in self.agents:
            raise ApiError(404, f"no agent called {agent_id!r}")
        q = dict(query)
        q["agent"] = [agent_id]
        return self.report_list(q)

    # -- models -----------------------------------------------------------
    def model_view(self, model: dict) -> dict:
        resolved = resolve_model(model, self.root)
        roles = resolved.get("roles") or ["curator"]
        by_role = {}
        for role in roles:
            eligibility = model_availability(model, self.root, role=role, env=os.environ)
            by_role[role] = {"available": eligibility["available"], "reason": eligibility["reason"],
                             "detail": eligibility["detail"]}
        allowed = [role for role, state in by_role.items() if state["available"]]
        available = bool(allowed)
        if allowed:
            availability = "available for role(s): " + ", ".join(allowed)
        else:
            availability = "; ".join(f"{role}: {state['detail']}" for role, state in by_role.items())
        return {
            "id": model["id"], "name": model["name"], "family": model["family"],
            "license": model.get("license"), "quantization": model.get("quantization"),
            "version": model.get("version"), "memory_mb": model.get("memory_mb"),
            "roles": resolved.get("roles") or [], "priority": resolved.get("priority", 0),
            "provider": resolved.get("provider", "managed"),
            "prestaged": bool(resolved.get("prestaged")),
            "api": resolved["api"], "installed": resolved["installed"],
            "available": available, "availability": availability,
            "available_by_role": by_role,
            "api_key_env": resolved.get("api_key_env"),
            "missing": resolved["missing"], "artifacts": resolved["artifacts"],
            "sampling": resolved["sampling"], "processes": [
                {"name": p["name"], "health": p["health"]} for p in resolved["processes"]
            ],
        }

    def model_views(self) -> list[dict]:
        return [self.model_view(self.models[mid]) for mid in sorted(self.models)]

    def model_detail(self, model_id: str) -> dict:
        model = self.models.get(model_id)
        if model is None:
            raise ApiError(404, f"no model called {model_id!r}")
        return self.model_view(model)

    def install_model(self, model_id: str) -> dict:
        model = self.models.get(model_id)
        if model is None:
            raise ApiError(404, f"no model called {model_id!r}")
        if model.get("provider") is not None:
            return {"job_id": None, "message": "remote provider model needs no local install"}
        resolved = resolve_model(model, self.root)
        if model.get("prestaged") or resolved.get("prestaged"):
            message = (
                f"{model_id} is prestaged: Pinax never downloads its weights. Stage the "
                "declared artifacts at a pinned revision under the model directory "
                "(see docs/deployment.md), then Pinax verifies their sha256 before start."
            )
            return {"job_id": None, "prestaged": True, "message": message,
                    "model_dir": str(resolved["dir"]), "missing": resolved["missing"],
                    "artifacts": len(model.get("artifacts") or []),
                    "instructions": [
                        "Stage every declared artifact under the model directory with the exact bytes and sha256.",
                        "See docs/deployment.md for the pinned Hugging Face revision and snapshot commands.",
                        "No background download runs; unverified files are refused at model start.",
                    ]}
        # The poll is presence/size; an actual install verifies declared hashes.
        bad = []
        for spec in model["artifacts"]:
            if spec.get("sha256"):
                ok, _detail = verify_artifact(spec, resolved["dir"])
                if not ok:
                    bad.append(spec)
        if resolved["installed"] and not bad:
            return {"job_id": None, "message": "already installed"}
        owner = "model:" + model_id
        with self._model_install_lock:
            latest = self.jobs.latest_for(owner)
            if latest is not None and latest.state == "running":
                return {"job_id": latest.id}
            for spec in bad:
                try:
                    target = safe_join(resolved["dir"], spec["path"])
                    target.unlink(missing_ok=True)
                    self._verified.pop(str(target), None)
                except (ArtifactError, OSError):
                    pass
            job = self.jobs.create(owner, "model-install")
            threading.Thread(target=self._run_model_install, args=(model, job), daemon=True).start()
        return {"job_id": job.id}

    def _run_model_install(self, model: dict, job) -> None:
        try:
            if model.get("prestaged"):
                raise ArtifactError("prestaged models are staged explicitly and never downloaded by Pinax")
            resolved = resolve_model(model, self.root)
            specs = {s["id"]: s for s in model["artifacts"]}
            pending = [a for a in resolved["artifacts"] if a.get("required", True) and a["state"] != "present"]
            job.update(phase="downloading", message="Preparing model files")
            for art in pending:
                spec = specs[art["id"]]
                job.artifact_progress(art["id"], 0, art.get("expected") or 0)
                job.log_line(f"downloading {art['label']}")

                def progress(done, total, _id=art["id"], _label=art["label"]):
                    job.artifact_progress(_id, done, total)
                    job.update(message=f"Downloading {_label}")

                download(spec, resolved["dir"], progress=progress)
                job.log_line(f"{art['label']}: verified")
            after = resolve_model(model, self.root)
            if not after["installed"]:
                raise ArtifactError("model files are incomplete: " + ", ".join(after["missing"]))
            for spec in model["artifacts"]:
                if spec.get("sha256"):
                    ok, detail = verify_artifact(spec, after["dir"])
                    if not ok:
                        raise ArtifactError(f"{spec['label']}: {detail}")
            job.finish("succeeded", phase="done", message="Model ready")
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
            job.finish("failed", phase="error", error=str(exc) or type(exc).__name__, message=str(exc)[:240])

    def _role_view(self, role: str, detail: dict, display_id: str | None) -> dict:
        selected_id = detail.get("model_id")
        model = self.models.get(selected_id or display_id) if (selected_id or display_id) else None
        view = self.model_view(model) if model else None
        if selected_id:
            eligibility = model_availability(model, self.root, role=role, env=os.environ)
            available = bool(eligibility["available"])
        else:
            available = False
        return {
            "role": role,
            "model_id": selected_id,
            "display_model_id": display_id,
            "model": view,
            "selected": selected_id is not None,
            "configured": model is not None,
            "installed": bool(view and view["installed"]),
            "available": available,
            "selection": detail.get("selection"),
            "skipped": detail.get("skipped") or [],
            "override": detail.get("override"),
        }

    def harness_view(self) -> dict:
        curator = self._role_view("curator", self.curator_detail, self.curator_display_id)
        evaluator = self._role_view("evaluator", self.evaluator_detail, self.evaluator_display_id)
        return {
            "model_id": curator["model_id"],
            "model": curator["model"],
            "configured": curator["configured"],
            "installed": curator["installed"],
            "available": curator["available"],
            "selection": curator["selection"],
            "skipped": curator["skipped"],
            "override": curator["override"],
            "display_model_id": curator["display_model_id"],
            "evaluator_model_id": evaluator["model_id"],
            "evaluator_model": evaluator["model"],
            "evaluator_selection": evaluator["selection"],
            "evaluator_skipped": evaluator["skipped"],
            "evaluator_override": evaluator["override"],
            "evaluator_available": evaluator["available"],
            "evaluator_configured": evaluator["configured"],
            "evaluator_installed": evaluator["installed"],
            "evaluator_display_model_id": evaluator["display_model_id"],
            "curator": curator,
            "evaluator": evaluator,
            "remote_roles": parse_remote_roles(),
            "prompts": {"briefing": "curator-v1", "field": "field-curator-v1",
                        "evaluation": "evaluator-v1"},
        }

    # -- cases ------------------------------------------------------------
    def create_case(self, payload: dict) -> dict:
        try:
            return self.cases.create(payload)
        except CaseError as exc:
            raise ApiError(400, str(exc)) from exc

    def case_list(self) -> list[dict]:
        return self.cases.list()

    def add_case_item(self, case_id: str, payload: dict) -> dict:
        try:
            return self.cases.add_item(case_id, payload)
        except CaseNotFound as exc:
            raise ApiError(404, str(exc)) from exc
        except CaseError as exc:
            raise ApiError(400, str(exc)) from exc

    def case_view(self, case_id: str) -> dict:
        try:
            case = self.cases.view(case_id)
        except CaseNotFound as exc:
            raise ApiError(404, str(exc)) from exc
        plan = plan_stages(case, self.agents)
        for entry in plan:
            agent = self.agents.get(entry["agent"]) or {}
            entry["agent_name"] = agent.get("name")
            entry["model"] = agent.get("model")
        case["plan"] = plan
        latest = {}
        for run in sorted(case.get("runs") or [], key=lambda r: r.get("finished_at") or ""):
            latest[run["stage_id"]] = run
        case["latest_runs"] = latest
        return case

    def case_file_path(self, case_id: str, item_id: str, index: int) -> Path:
        try:
            case = self.cases.get(case_id)
        except CaseNotFound as exc:
            raise ApiError(404, str(exc)) from exc
        item = next((i for i in case.get("items") or [] if i["id"] == item_id), None)
        if item is None:
            raise ApiError(404, f"no data point called {item_id!r}")
        try:
            return self.cases.item_path(case_id, item, int(index))
        except (CaseError, IndexError, ValueError) as exc:
            raise ApiError(404, "no such file") from exc

    def submit_case_run(self, case_id: str, payload: dict | None = None) -> dict:
        try:
            case = self.cases.get(case_id)
        except CaseNotFound as exc:
            raise ApiError(404, str(exc)) from exc
        if not case.get("items"):
            raise ApiError(409, "add at least one data point before running the analysis")
        latest = self.jobs.latest_for(case_id)
        if latest is not None and latest.kind == "case" and latest.state == "running":
            return {"job_id": latest.id}
        force = bool((payload or {}).get("force", False))
        job = self.jobs.create(case_id, "case")
        title = case.get("title") or case_id
        self.slot.submit(job, lambda j: run_case(self, j, case_id, force), label=f"Case: {title}")
        return {"job_id": job.id}

    def cancel_case(self, case_id: str, payload: dict | None = None) -> dict:
        try:
            self.cases.get(case_id)
        except CaseNotFound as exc:
            raise ApiError(404, str(exc)) from exc
        payload = payload or {}
        job_id = payload.get("job_id") or (
            self.jobs.latest_for(case_id).id
            if self.jobs.latest_for(case_id) is not None and self.jobs.latest_for(case_id).kind == "case"
            else None
        )
        if not job_id:
            raise ApiError(409, "this case has no run to cancel")
        job = self.jobs.get(job_id)
        if job is None:
            raise ApiError(404, f"no job called {job_id!r}")
        if job.kind != "case" or job.pack_id != case_id:
            raise ApiError(400, "that job does not belong to this case")
        cancelled = self.slot.cancel(job_id)
        if not cancelled:
            raise ApiError(409, "the job is no longer running")
        return {"job_id": job_id, "cancelled": True}

    # -- briefings --------------------------------------------------------
    def submit_briefing(self, payload: dict | None) -> dict:
        payload = payload or {}
        agents = payload.get("agents")
        if agents is not None:
            if not isinstance(agents, list) or not all(isinstance(a, str) for a in agents):
                raise ApiError(400, "agents must be a list of agent ids")
            unknown = [a for a in agents if a not in self.agents]
            if unknown:
                raise ApiError(400, "unknown agent(s): " + ", ".join(unknown))
        since = payload.get("since")
        until = payload.get("until")
        try:
            since_dt = parse_time(since) if since else None
            until_dt = parse_time(until) if until else None
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "since/until must be ISO-8601 timestamps") from exc
        if since_dt and until_dt and since_dt >= until_dt:
            raise ApiError(400, "since must be before until")
        job = self.jobs.create("briefings", "briefing")
        self.slot.submit(
            job, lambda j: run_briefing(self, j, agent_ids=agents, since=since, until=until),
            label="Fleet briefing",
        )
        return {"job_id": job.id}

    def briefing_summary(self, briefing: dict) -> dict:
        synthesis = briefing.get("synthesis") or {}
        return {
            "id": briefing["id"], "generated_at": briefing.get("generated_at"),
            "period": briefing.get("period"), "agents": briefing.get("agents"),
            "status": synthesis.get("status"), "model": synthesis.get("model"),
            "reason": synthesis.get("reason"), "feedback": len(briefing.get("feedback") or []),
        }

    def briefing_list(self) -> list[dict]:
        return [self.briefing_summary(b) for b in self.briefings.list()]

    def briefing_detail(self, briefing_id: str) -> dict:
        briefing = self.briefings.get(briefing_id)
        if briefing is None:
            raise ApiError(404, f"no briefing called {briefing_id!r}")
        return briefing

    # -- evaluations ------------------------------------------------------
    def submit_evaluation(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or "target" not in payload:
            raise ApiError(400, "target is required")
        try:
            target = validate_target(payload.get("target"))
        except EvaluationError as exc:
            raise ApiError(400, str(exc)) from exc
        if target["type"] == "briefing":
            if self.briefings.get(target["id"]) is None:
                raise ApiError(404, f"no briefing called {target['id']!r}")
            owner = "evaluation:" + target["id"]
            label = f"Evaluation: {target['id']}"
        else:
            try:
                report = self.cases.get_report(target["case_id"], target["report_id"])
            except (CaseNotFound, CaseError) as exc:
                raise ApiError(404, str(exc)) from exc
            if report is None:
                raise ApiError(404, f"no report called {target['report_id']!r}")
            owner = "evaluation:" + target["case_id"] + ":" + target["report_id"]
            label = f"Evaluation: {target['case_id']}/{target['report_id']}"
        latest = self.jobs.latest_for(owner)
        if latest is not None and latest.kind == "evaluation" and latest.state == "running":
            return {"job_id": latest.id}
        job = self.jobs.create(owner, "evaluation")
        self.slot.submit(job, lambda j: run_evaluation(self, j, target), label=label)
        return {"job_id": job.id}

    def evaluation_list(self, query: dict | None = None) -> list[dict]:
        query = query or {}

        def first(name):
            value = query.get(name)
            if isinstance(value, list):
                return value[0] if value else None
            return value

        try:
            return self.evaluations.list(target_type=first("target_type"),
                                         target_id=first("target_id"), limit=100)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "bad evaluation query") from exc

    def evaluation_detail(self, evaluation_id: str) -> dict:
        evaluation = self.evaluations.get(evaluation_id)
        if evaluation is None:
            raise ApiError(404, f"no evaluation called {evaluation_id!r}")
        return evaluation

    # -- model slot / bundles --------------------------------------------
    def cancel_job(self, job_id: str | None) -> dict:
        if not isinstance(job_id, str) or not job_id:
            raise ApiError(400, "job_id is required")
        job = self.jobs.get(job_id)
        if job is None:
            raise ApiError(404, f"no job called {job_id!r}")
        if not self.slot.cancel(job_id):
            raise ApiError(409, "the job is no longer running")
        return {"job_id": job_id, "cancelled": True}

    def scheduler_view(self) -> dict:
        snap = self.slot.snapshot()
        snap["stale_hours"] = self._stale_hours()
        return snap

    def _evict_reader(self, owner: str) -> None:
        # Wait for an in-flight reader start to register its process before
        # stopping it; then the queued job can safely start its own bundle.
        with self._bundle_lock:
            try:
                self.supervisor.stop(owner)
            finally:
                if self._interactive_pack == owner:
                    self._interactive_pack = None

    def _reclaim_all_bundles(self) -> None:
        """Stop every running model bundle, or refuse if one cannot be stopped."""
        with self._bundle_lock:
            self._reclaim_all_bundles_locked()

    def _reclaim_all_bundles_locked(self) -> None:
        for pack in self.packs.values():
            resolved = resolve_pack(pack, self.root)
            processes = resolved["processes"]
            if not processes:
                continue
            states = self.supervisor.status(pack["id"], processes)
            if any(p.get("running") and not p.get("owned") for p in states):
                raise BundleError(
                    f"{pack['id']} has a model process running outside Pinax; stop it before starting another model"
                )
            if any(p.get("running") for p in states):
                self.supervisor.stop(pack["id"])
        for model_id, model in self.models.items():
            try:
                resolved = resolve_model(model, self.root)
            except Exception:
                continue
            owner = "model:" + model_id
            states = self.supervisor.status(owner, resolved["processes"])
            if any(p.get("running") and not p.get("owned") for p in states):
                raise BundleError(
                    f"model {model_id} is running outside Pinax; stop it before starting another model"
                )
            if any(p.get("running") for p in states):
                self.supervisor.stop(owner)

    def stop_all_readers(self) -> None:
        self._reclaim_all_bundles()

    def _check_bundle_memory(self, bundle: dict) -> None:
        raw = os.environ.get("PINAX_MODEL_MEMORY_MB")
        if not raw:
            return
        try:
            limit = float(raw)
        except ValueError:
            return
        need = bundle.get("memory_mb")
        if need is None and "model" in bundle:
            need = (self.models.get(bundle["model"]) or {}).get("memory_mb")
        if need is not None and float(need) > limit:
            raise BundleError(
                f"this model stage needs about {int(float(need))} MB but PINAX_MODEL_MEMORY_MB is {int(limit)} MB"
            )

    def start_bundle(self, bundle: dict) -> dict:
        self._check_bundle_memory(bundle)
        if "pack" in bundle:
            return self._start_pack_bundle(bundle["pack"])
        if "model" in bundle:
            return self._start_model_bundle(bundle["model"], role=bundle.get("role"))
        raise BundleError("bundle needs either a pack or a model")

    def stop_bundle(self, bundle: dict) -> None:
        if "pack" in bundle:
            self.supervisor.stop(bundle["pack"])
        elif "model" in bundle:
            self.supervisor.stop("model:" + bundle["model"])

    def _start_pack_bundle(self, pack_id: str) -> dict:
        pack = self.pack(pack_id)
        resolved = resolve_pack(pack, self.root)
        if not resolved["engine_present"]:
            raise BundleError("the engine checkout for " + pack_id + " is missing")
        if not resolved["ready"]:
            missing = [a["label"] for a in resolved["artifacts"]
                       if a.get("required", True) and a["state"] != "present"]
            raise BundleError("the model pack for " + pack_id + " is incomplete: " + ", ".join(missing))
        bad = self._verify_all(pack, resolved)
        if bad:
            raise BundleError("artifact verification failed for " + pack_id + ": "
                              + "; ".join(f"{b['label']} ({b['detail']})" for b in bad))
        if not resolved["processes"]:
            # A pack that starts nothing takes no model slot: it must not evict
            # a reader that is serving a session right now.
            return {"pack": pack_id}
        self._reclaim_all_bundles()
        result = self.supervisor.start(pack_id, resolved["processes"], resolved["engine"])
        if not result.get("ok"):
            raise BundleError(result.get("error") or f"could not start {pack_id}")
        states = self.supervisor.status(pack_id, resolved["processes"])
        if any(p.get("running") and not p.get("owned") for p in states):
            self.supervisor.stop(pack_id)
            raise BundleError(f"{pack_id} adopted a model server Pinax did not start")
        return {"pack": pack_id}

    def _start_model_bundle(self, model_id: str, role: str | None = None) -> dict:
        model = self.models.get(model_id) if isinstance(model_id, str) else None
        if model is None:
            if model_id is None:
                raise BundleError(f"no {role or 'curator'} model is available: "
                                  f"{self.curator_selection if role in (None, 'curator') else self.evaluator_selection}")
            raise BundleError(f"no model called {model_id!r}")
        resolved = resolve_model(model, self.root)
        if resolved.get("provider") == "openai-compatible":
            eligibility = model_availability(model, self.root, role=role, env=os.environ)
            if not eligibility["available"]:
                raise BundleError(
                    f"remote model {model_id} is not available for role {role!r}: {eligibility['detail']}"
                )
            # A remote call starts no local bundle. It must not evict a
            # running reader or stop a local model it does not use.
            return resolved
        if role is not None and role not in (resolved.get("roles") or []):
            raise BundleError(f"model {model_id} does not declare role {role!r}")
        self._reclaim_all_bundles()
        if not resolved["installed"]:
            raise BundleError(f"model {model_id} is not installed: " + ", ".join(resolved["missing"]))
        for spec in model["artifacts"]:
            if not spec.get("sha256"):
                continue
            path = safe_join(resolved["dir"], spec["path"])
            if path.is_file():
                stat = path.stat()
                cached = self._verified.get(str(path))
                if cached == (stat.st_mtime_ns, stat.st_size, spec["sha256"]):
                    continue
            ok, detail = verify_artifact(spec, resolved["dir"])
            if not ok:
                raise BundleError(f"model {model_id} failed verification: {detail}")
            if path.is_file():
                stat = path.stat()
                self._verified[str(path)] = (stat.st_mtime_ns, stat.st_size, spec["sha256"])
        resolved["dir"].mkdir(parents=True, exist_ok=True)
        owner = "model:" + model_id
        result = self.supervisor.start(owner, resolved["processes"], resolved["dir"])
        if not result.get("ok"):
            raise BundleError(result.get("error") or f"could not start model {model_id}")
        states = self.supervisor.status(owner, resolved["processes"])
        if any(p.get("running") and not p.get("owned") for p in states):
            self.supervisor.stop(owner)
            raise BundleError(f"model {model_id} adopted a server Pinax did not start")
        return {**resolved, "served_as": model.get("served_as") or model["name"]}

    def pack_api_base(self, pack_id: str, process_name: str) -> str:
        pack = self.pack(pack_id)
        resolved = resolve_pack(pack, self.root)
        for process in resolved["processes"]:
            if process["name"] == process_name and process.get("health"):
                parsed = urlparse(process["health"])
                return f"{parsed.scheme}://{parsed.netloc}"
        ui = resolved.get("ui_url") or ""
        parsed = urlparse(ui)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        raise BundleError(f"could not determine an API base for {pack_id}/{process_name}")

    def pack(self, pack_id: str) -> dict:
        pack = self.packs.get(pack_id)
        if pack is None:
            raise ApiError(404, f"no capability called {pack_id!r}")
        return pack

    def _install_summary(self, pack_id: str) -> dict:
        job = self.jobs.latest_for(pack_id)
        if job is None:
            return {"state": "idle"}
        snap = job.snapshot(log_tail=0)
        return {
            "state": snap["state"],
            "phase": snap["phase"],
            "progress": snap["progress"],
            "message": snap["message"],
            "error": snap["error"],
            "job_id": snap["id"],
        }

    def _verify_all(self, pack: dict, resolved: dict) -> list[dict]:
        """Return the artifacts whose declared sha256 does not match the file.

        The per-poll state is size-only because hashing gigabytes on every poll
        is not honest to the CPU. This is the real check, run on install and
        before activation. Successful hashes are cached by (mtime, size, sha).
        """
        specs = {spec["id"]: spec for spec in pack["artifacts"]}
        bad: list[dict] = []
        for art in resolved["artifacts"]:
            if not art["required"]:
                continue
            spec = specs.get(art["id"])
            if not spec or not spec.get("sha256"):
                continue
            if spec.get("path"):
                path = safe_join(resolved["engine"], spec["path"])
                if path.is_file():
                    stat = path.stat()
                    cached = self._verified.get(str(path))
                    if cached == (stat.st_mtime_ns, stat.st_size, spec["sha256"]):
                        continue
                    ok, detail = verify_artifact(spec, resolved["engine"])
                    if ok:
                        self._verified[str(path)] = (stat.st_mtime_ns, stat.st_size, spec["sha256"])
                        continue
                else:
                    ok, detail = verify_artifact(spec, resolved["engine"])
            else:
                ok, detail = verify_artifact(spec, resolved["engine"])
            if not ok:
                bad.append({"id": art["id"], "label": art["label"], "detail": detail})
        return bad

    def view(self, pack: dict) -> dict:
        resolved = resolve_pack(pack, self.root)
        processes = self.supervisor.status(pack["id"], resolved["processes"])
        if processes:
            active = all(p["running"] and p["healthy"] for p in processes)
        else:
            # A static pack has no process to health-check, so its "active"
            # state is readiness plus a genuine hash check.
            active = resolved["ready"] and not self._verify_all(pack, resolved)
        return {
            "id": pack["id"],
            "name": pack["name"],
            "tagline": pack["tagline"],
            "summary": pack["summary"],
            "kind": pack["kind"],
            "reads": pack.get("reads"),
            "answers": pack.get("answers"),
            "repo": (pack.get("engine") or {}).get("repo"),
            "env": (pack.get("engine") or {}).get("dir_env"),
            "engine": {"present": resolved["engine_present"], "missing": resolved["missing_requires"]},
            "artifacts": resolved["artifacts"],
            "size_bytes": resolved["size_bytes"],
            "download_bytes": resolved["download_bytes"],
            "acquisition": resolved["acquisition"],
            "ready": resolved["ready"],
            "active": active,
            "processes": processes,
            "ui_url": resolved["ui_url"],
            "install": self._install_summary(pack["id"]),
        }

    def capabilities(self) -> list[dict]:
        return [self.view(pack) for pack in self.packs.values()]

    def install(self, pack_id: str) -> dict:
        pack = self.pack(pack_id)
        resolved = resolve_pack(pack, self.root)
        if not resolved["engine_present"]:
            raise ApiError(409, "the engine checkout is missing: " + ", ".join(resolved["missing_requires"]))
        bad = self._verify_all(pack, resolved)
        with self._install_lock:
            latest = self.jobs.latest_for(pack_id)
            if latest is not None and latest.state == "running":
                return {"job_id": latest.id}
            if resolved["ready"] and not bad:
                return {"job_id": None, "message": "already installed"}
            job = self.jobs.create(pack_id, "install")
            threading.Thread(target=self._run_install, args=(pack, job), daemon=True).start()
        return {"job_id": job.id}

    def _run_install(self, pack: dict, job) -> None:
        try:
            resolved = resolve_pack(pack, self.root)
            bad = self._verify_all(pack, resolved)
            if bad:
                # A same-size-but-wrong file cannot be trusted and cannot simply
                # be overwritten in place by an installer that skips existing
                # files. Remove it so the download or the installer replaces it.
                specs = {spec["id"]: spec for spec in pack["artifacts"]}
                for item in bad:
                    spec = specs[item["id"]]
                    if spec.get("path"):
                        target = safe_join(resolved["engine"], spec["path"])
                        target.unlink(missing_ok=True)
                        self._verified.pop(str(target), None)
                    job.log_line(f"{item['label']}: {item['detail']}")
                resolved = resolve_pack(pack, self.root)
            if resolved["acquisition"] == "installer":
                self._run_commands(pack, resolved, job)
            else:
                self._run_downloads(pack, resolved, job)
            after = resolve_pack(pack, self.root)
            missing = [a["label"] for a in after["artifacts"] if a["required"] and a["state"] != "present"]
            if missing:
                raise ArtifactError("finished, but required artifacts are still missing: " + ", ".join(missing))
            bad = self._verify_all(pack, after)
            if bad:
                raise ArtifactError(
                    "verification failed after install: "
                    + "; ".join(f"{b['label']} ({b['detail']})" for b in bad)
                )
            if not after["ready"]:
                reasons = []
                if after["missing_requires"]:
                    reasons.append("engine requirements missing: " + ", ".join(after["missing_requires"]))
                if not after["ui_ready"]:
                    reasons.append(f"UI file missing: {after['ui_url']}")
                raise ArtifactError(
                    "install finished, but the capability is not ready"
                    + (": " + "; ".join(reasons) if reasons else "")
                )
            job.finish("succeeded", phase="done", message="Ready")
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
            job.finish("failed", phase="error", error=str(exc) or type(exc).__name__,
                       message=str(exc)[:240])

    def _run_downloads(self, pack: dict, resolved: dict, job) -> None:
        engine = resolved["engine"]
        pending = [a for a in resolved["artifacts"] if a["required"] and a["state"] != "present"]
        specs = {spec["id"]: spec for spec in pack["artifacts"]}
        job.update(phase="downloading", message="Preparing downloads")
        for art in pending:
            spec = specs[art["id"]]
            job.artifact_progress(art["id"], 0, art["expected"] or 0)
            job.log_line(f"downloading {art['label']}")

            def progress(done, total, _id=art["id"], _label=art["label"]):
                job.artifact_progress(_id, done, total)
                job.update(message=f"Downloading {_label}")

            download(spec, engine, progress=progress)
            job.log_line(f"{art['label']}: verified")

    def _run_commands(self, pack: dict, resolved: dict, job) -> None:
        engine = resolved["engine"]
        commands = (pack.get("install") or {}).get("commands") or []
        job.update(phase="installing", message="Running the pack installer")
        for command in commands:
            argv = expand_argv(command["argv"], engine, resolved["python"])
            label = command.get("label") or "Installing"
            job.update(message=label)
            job.log_line(label)
            job.log_line("$ " + " ".join(argv))
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=str(engine),
                    env=os.environ.copy(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
            except OSError as exc:
                raise ArtifactError(f"could not start {argv[0]}: {exc}") from exc

            def pump(stream, _job=job):
                for raw in stream:
                    for piece in raw.replace("\r", "\n").split("\n"):
                        if piece.strip():
                            _job.log_line(piece)

            reader = threading.Thread(target=pump, args=(proc.stdout,), daemon=True)
            reader.start()
            timeout = float(command.get("timeout_s") or 7200)
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                proc.kill()
                proc.wait()
                reader.join(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                raise ArtifactError(f"installer timed out after {int(timeout)}s") from exc
            reader.join(timeout=10)
            if proc.stdout:
                proc.stdout.close()
            if code != 0:
                raise ArtifactError(f"installer exited with code {code}")

    def activate(self, pack_id: str) -> dict:
        pack = self.pack(pack_id)
        resolved = resolve_pack(pack, self.root)
        if not resolved["engine_present"]:
            raise ApiError(409, "the engine checkout is missing: " + ", ".join(resolved["missing_requires"]))
        if not resolved["ready"]:
            missing = [a["label"] for a in resolved["artifacts"]
                       if a["required"] and a["state"] != "present"]
            raise ApiError(409, "the model pack is incomplete: " + ", ".join(missing))
        bad = self._verify_all(pack, resolved)
        if bad:
            raise ApiError(
                409,
                "artifact verification failed: "
                + "; ".join(f"{b['label']} ({b['detail']})" for b in bad)
                + ". Install the pack again to repair it.",
            )
        if not resolved["processes"]:
            return self.view(pack)
        with self._bundle_lock:
            self._reap_dead_reader()
            if self._interactive_pack == pack_id:
                return self.view(pack)
            try:
                self.slot.acquire_interactive(pack_id, label=f"reader {pack['name']}")
            except SlotBusy as exc:
                raise ApiError(409, str(exc)) from exc
            self._interactive_pack = pack_id
            try:
                # Keep _bundle_lock while the process starts. A queued model job
                # waits for the slot; its evict callback waits for this lock, so
                # the reader can never start alongside the job's bundle.
                result = self.supervisor.start(pack_id, resolved["processes"], resolved["engine"])
            except Exception:
                self._interactive_pack = None
                self.slot.release_interactive(pack_id)
                raise
            if not result["ok"]:
                self._interactive_pack = None
                self.slot.release_interactive(pack_id)
                raise ApiError(502, result.get("error") or "could not start the capability")
        return self.view(pack)

    def deactivate(self, pack_id: str) -> dict:
        pack = self.pack(pack_id)
        with self._bundle_lock:
            result = self.supervisor.stop(pack_id)
            if self._interactive_pack == pack_id:
                self._interactive_pack = None
                self.slot.release_interactive(pack_id)
        view = self.view(pack)
        view["stopped"] = result.get("stopped", [])
        view["external_left_running"] = bool(result.get("external_left_running"))
        return view

    def _pack_running(self, pack_id: str) -> bool:
        pack = self.packs.get(pack_id)
        if pack is None:
            return False
        resolved = resolve_pack(pack, self.root)
        states = self.supervisor.status(pack_id, resolved["processes"])
        return any(state.get("running") for state in states)

    def _reap_dead_reader(self) -> None:
        """Release the slot if the interactive reader it names is no longer up."""
        owner = self._interactive_pack
        if not owner:
            return
        if self._pack_running(owner):
            return
        self.supervisor.stop(owner)
        self._interactive_pack = None
        self.slot.release_interactive(owner)

    def job(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job is None:
            raise ApiError(404, f"no job called {job_id!r}")
        return job.snapshot()


class Handler(BaseHTTPRequestHandler):
    server_version = "Pinax/" + __version__

    def log_message(self, fmt, *args):
        pass

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def _json(self, obj, status: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _body(self, limit: int = MAX_BODY) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError(400, "bad Content-Length") from exc
        if length > limit:
            raise ApiError(413, "request too large")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(400, f"bad JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ApiError(400, "request body must be a JSON object")
        return payload

    def do_GET(self):
        try:
            self._get()
        except ApiError as exc:
            self._error(exc.status, exc.message)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, "internal error")

    def _get(self) -> None:
        app = self.app
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        parts = [p for p in path.split("/") if p]
        if path == "/api/health":
            caps = app.capabilities()
            self._json({
                "ok": True,
                "name": "pinax",
                "version": __version__,
                "packs": len(caps),
                "active": [c["id"] for c in caps if c["active"]],
                "agents": len(app.agents),
                "reports": app.reports.count(),
                "cases": len(app.cases.list()),
                "evaluations": app.evaluations.count(),
            })
            return
        if path == "/api/capabilities":
            self._json({"capabilities": app.capabilities()})
            return
        if path.startswith("/api/capabilities/"):
            rest = path[len("/api/capabilities/"):].strip("/")
            if "/" in rest:
                raise ApiError(404, "not found")
            self._json(app.view(app.pack(rest)))
            return
        if path.startswith("/api/jobs/"):
            self._json(app.job(path[len("/api/jobs/"):].strip("/")))
            return
        if path == "/api/scheduler":
            self._json(app.scheduler_view())
            return
        if path == "/api/harness":
            self._json(app.harness_view())
            return
        if path == "/api/models":
            self._json({"models": app.model_views()})
            return
        if len(parts) == 3 and parts[:2] == ["api", "models"]:
            self._json(app.model_detail(parts[2]))
            return
        if path == "/api/agents":
            self._json({"agents": app.agent_views()})
            return
        if len(parts) == 3 and parts[:2] == ["api", "agents"]:
            self._json(app.agent_detail(parts[2]))
            return
        if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "reports":
            self._json({"reports": app.agent_reports(parts[2], query)})
            return
        if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "feedback":
            self._json({"feedback": app.agent_feedback(parts[2])})
            return
        if path == "/api/reports":
            self._json({"reports": app.report_list(query)})
            return
        if len(parts) == 3 and parts[:2] == ["api", "reports"]:
            self._json(app.report_detail(parts[2]))
            return
        if path == "/api/cases":
            self._json({"cases": app.case_list()})
            return
        if len(parts) == 7 and parts[:2] == ["api", "cases"] and parts[3] == "items" and parts[5] == "files":
            target = app.case_file_path(parts[2], parts[4], int(parts[6]) if parts[6].isdigit() else -1)
            if not target.is_file():
                raise ApiError(404, "not found")
            # Photos are previewed inline; every other uploaded file is an
            # opaque attachment. Never render an uploaded HTML/SVG on this origin.
            is_image = target.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            self._send_file(target, attachment=not is_image, octet=not is_image)
            return
        if len(parts) == 3 and parts[:2] == ["api", "cases"]:
            self._json(app.case_view(parts[2]))
            return
        if path == "/api/briefings":
            self._json({"briefings": app.briefing_list()})
            return
        if len(parts) == 3 and parts[:2] == ["api", "briefings"]:
            self._json(app.briefing_detail(parts[2]))
            return
        if path == "/api/evaluations":
            self._json({"evaluations": app.evaluation_list(query)})
            return
        if len(parts) == 3 and parts[:2] == ["api", "evaluations"]:
            self._json(app.evaluation_detail(parts[2]))
            return
        if path.startswith("/api/"):
            raise ApiError(404, "not found")
        self._static(path)

    def _send_file(self, target: Path, *, attachment: bool = False, octet: bool = False) -> None:
        data = target.read_bytes()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if attachment or octet:
            ctype = "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        if attachment:
            clean = target.name.replace('"', "").replace("\r", "").replace("\n", "")
            self.send_header("Content-Disposition", f'attachment; filename="{clean}"')
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path: str) -> None:
        if path.startswith("/packs/"):
            # A static capability's own files, e.g. one HTML atlas.
            root = (self.app.root / "packs").resolve()
            target = (root / path[len("/packs/"):]).resolve()
            if target != root and root not in target.parents:
                raise ApiError(404, "not found")
            if not target.is_file():
                raise ApiError(404, "not found")
            self._send_file(target)
            return
        root = (self.app.root / "web").resolve()
        if path in ("", "/"):
            path = "/index.html"
        target = (root / path.lstrip("/")).resolve()
        if target != root and root not in target.parents:
            raise ApiError(404, "not found")
        if not target.is_file():
            raise ApiError(404, "not found")
        self._send_file(target)

    def _allowed_post(self) -> bool:
        """Refuse cross-origin mutation and DNS-rebinding hosts.

        A local API with no auth is still open to a web page the user happens
        to have open: a fetch() from another origin can POST here without
        reading the response. Same-origin is checked against Host, and while
        bound to loopback only loopback Host names (plus explicitly trusted
        proxy hosts from PINAX_TRUSTED_HOSTS) are accepted.
        """
        host = self.headers.get("Host", "").strip().lower()
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlparse(origin)
            if parsed.netloc.lower() != host:
                return False
        bound_host, bound_port = self.server.server_address[:2]
        if bound_host in ("127.0.0.1", "localhost", "::1"):
            allowed_hosts = {
                f"127.0.0.1:{bound_port}",
                f"localhost:{bound_port}",
                f"[::1]:{bound_port}",
            }
            allowed_hosts.update(parse_trusted_hosts())
            if host not in allowed_hosts:
                return False
        return True

    def do_POST(self):
        try:
            if not self._allowed_post():
                raise ApiError(403, "cross-origin request refused")
            path = urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            limit = MAX_BODY
            if len(parts) == 4 and parts[:2] == ["api", "cases"] and parts[3] == "items":
                limit = 40 * 1024 * 1024
            elif len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "reports":
                limit = 64 * 1024
            body = self._body(limit)
            if len(parts) == 4 and parts[:2] == ["api", "capabilities"]:
                pack_id, action = parts[2], parts[3]
                if action == "install":
                    self._json(self.app.install(pack_id))
                    return
                if action == "activate":
                    self._json(self.app.activate(pack_id))
                    return
                if action == "deactivate":
                    self._json(self.app.deactivate(pack_id))
                    return
            if path == "/api/agents/reload":
                self._json(self.app.reload_agents())
                return
            if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "reports":
                result = self.app.submit_report(parts[2], body)
                self._json(result, 200 if result.get("duplicate") else 201)
                return
            if len(parts) == 4 and parts[:2] == ["api", "models"] and parts[3] == "install":
                self._json(self.app.install_model(parts[2]))
                return
            if path == "/api/cases":
                self._json(self.app.create_case(body))
                return
            if len(parts) == 4 and parts[:2] == ["api", "cases"] and parts[3] == "items":
                self._json(self.app.add_case_item(parts[2], body))
                return
            if len(parts) == 4 and parts[:2] == ["api", "cases"] and parts[3] == "run":
                self._json(self.app.submit_case_run(parts[2], body))
                return
            if len(parts) == 4 and parts[:2] == ["api", "cases"] and parts[3] == "cancel":
                self._json(self.app.cancel_case(parts[2], body))
                return
            if path == "/api/briefings":
                self._json(self.app.submit_briefing(body))
                return
            if path == "/api/evaluations":
                self._json(self.app.submit_evaluation(body))
                return
            if path == "/api/scheduler/cancel":
                self._json(self.app.cancel_job(body.get("job_id")))
                return
            raise ApiError(404, "not found")
        except ApiError as exc:
            self._error(exc.status, exc.message)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self._error(500, "internal error")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pinax",
        description="A local shell for regenerative-agriculture capability packs",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--root", default=None,
                        help="Pinax root containing web/, packs/, models/, agents/ and data/ "
                             "(default: PINAX_HOME or the checkout containing this package)")
    parser.add_argument("--open", action="store_true", help="open the app in a browser")
    args = parser.parse_args(argv)

    root_value = args.root or os.environ.get("PINAX_HOME") or Path(__file__).resolve().parent.parent
    root = Path(root_value).expanduser().resolve()
    try:
        app = App(root)
    except (PackError, AgentError, ModelError) as exc:
        print(f"configuration error: {exc}")
        return 2
    try:
        httpd = Server((args.host, args.port), Handler)
    except OSError as exc:
        print(f"could not bind {args.host}:{args.port}: {exc}")
        return 1
    httpd.app = app  # type: ignore[attr-defined]
    url = f"http://{args.host}:{args.port}"
    print(f"Pinax is running at {url}")
    print(f"  packs: {', '.join(app.packs) or 'none'}")
    print("  press Ctrl+C to stop")
    atexit.register(app.shutdown)

    def stop(_signum, _frame):
        # Turn SIGTERM into the same path as Ctrl+C so the capabilities the hub
        # started are stopped with it instead of being orphaned.
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, stop)
    except (ValueError, OSError):
        pass
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
