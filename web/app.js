(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const S = {
    caps: [],
    cardIds: null,
    view: "shelf",
    readerId: null,
    readerSrc: null,
    dialogId: null,
    dialogJob: null,
    autoActivate: new Set(),
    activating: new Set(),
    busy: new Set(),
    cases: [],
    caseId: null,
    caseData: null,
    agents: [],
    harness: null,
    agentId: null,
    briefings: [],
    briefingId: null,
    briefingData: null,
    briefingEvaluations: [],
    caseEvaluations: [],
    evaluationId: null,
    evaluationData: null,
    slot: null,
  };

  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // A capability's ui is a loopback URL because the engine binds to 127.0.0.1.
  // When this page is opened from another device (the usual Tailscale case),
  // that loopback address is the viewer's machine, not the hub's. Tailscale
  // Serve exposes each engine port on the same port of this node's HTTPS name,
  // so keep the port and swap the host when the shell itself is not loopback.
  function readerUrl(url) {
    if (!url) return url;
    let parsed;
    try {
      parsed = new URL(url, window.location.href);
    } catch {
      return url;
    }
    const loopback = ["127.0.0.1", "localhost", "::1", "[::1]"];
    if (!loopback.includes(parsed.hostname)) return url;
    if (loopback.includes(window.location.hostname)) return url;
    parsed.protocol = "https:";
    parsed.hostname = window.location.hostname;
    return parsed.toString();
  }

  // Framed readers hide their own brand and duplicate title bar; opening a
  // reader in a new tab keeps the standalone page untouched.
  function embedUrl(url) {
    if (!url) return url;
    try {
      const parsed = new URL(url, window.location.href);
      parsed.searchParams.set("embed", "1");
      return parsed.toString();
    } catch {
      return url;
    }
  }

  function fmtBytes(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "";
    n = Number(n);
    if (n < 1024) return `${n} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let i = -1;
    do {
      n /= 1024;
      i += 1;
    } while (n >= 1024 && i < units.length - 1);
    return `${n >= 100 ? n.toFixed(0) : n.toFixed(1)} ${units[i]}`;
  }

  function toast(msg, ms = 4600) {
    const el = $("toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => {
      el.hidden = true;
    }, ms);
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    let data = {};
    try {
      data = await res.json();
    } catch {
      /* an empty or non-JSON error body */
    }
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  function capById(id) {
    return S.caps.find((c) => c.id === id);
  }

  function statusOf(cap) {
    const install = cap.install || { state: "idle" };
    if (!cap.engine || !cap.engine.present) return { tone: "warn", label: "Engine missing" };
    if (install.state === "running") {
      return { tone: "warn", label: cap.acquisition === "installer" ? "Installing" : "Downloading" };
    }
    if (cap.active) return { tone: "active", label: "Active" };
    if (cap.ready) return { tone: "ready", label: "Ready" };
    if (install.state === "failed") return { tone: "error", label: "Needs attention" };
    return { tone: "idle", label: "Not installed" };
  }

  function setText(el, text) {
    if (el && el.textContent !== text) el.textContent = text;
  }

  function setHTML(el, html, sig) {
    if (!el || el.dataset.sig === sig) return;
    el.dataset.sig = sig;
    el.innerHTML = html;
  }

  function artifactsMeta(cap) {
    const count = (cap.artifacts || []).length;
    let meta = `${count} ${count === 1 ? "file" : "files"}`;
    if (cap.size_bytes) meta += ` · ${fmtBytes(cap.size_bytes)}`;
    return meta;
  }

  function engineNotice(cap) {
    const env = cap.env
      ? `or set <code>${esc(cap.env)}</code> to its path`
      : "or put it beside this app";
    if (cap.repo) {
      return `<b>The engine checkout is missing.</b> Clone <a href="${esc(cap.repo)}" target="_blank" rel="noopener">${esc(cap.repo)}</a> beside this app ${env}, then reload.`;
    }
    return `<b>The engine checkout is missing.</b> Put the engine beside this app ${env}, then reload.`;
  }

  /* ---------- shelf cards ---------- */

  function cardMarkup(cap, index) {
    const glyph = esc(String(cap.name || "?").trim().charAt(0).toUpperCase());
    return `
      <article class="card" data-id="${esc(cap.id)}">
        <span class="card-watermark" aria-hidden="true">${glyph}</span>
        <div class="card-head">
          <span class="card-no">${String(index + 1).padStart(2, "0")}</span>
          <span class="card-kind">${esc(cap.kind || "capability")}</span>
          <span class="badge" data-role="state"></span>
        </div>
        <h3 class="card-name">${esc(cap.name)}</h3>
        <p class="card-tag">${esc(cap.tagline)}</p>
        <p class="card-summary">${esc(cap.summary)}</p>
        <dl class="facts">
          <div><dt>Reads</dt><dd>${esc(cap.reads || "—")}</dd></div>
          <div><dt>Answers</dt><dd>${esc(cap.answers || "—")}</dd></div>
        </dl>
        <div class="packline">
          <div class="packline-info">
            <span class="packlabel">Model pack</span>
            <span class="packmeta" data-role="packmeta"></span>
          </div>
          <button class="link" type="button" data-action="pack" data-id="${esc(cap.id)}" aria-label="Model pack details for ${esc(cap.name)}">Details <span aria-hidden="true">→</span></button>
        </div>
        <div class="job" data-role="job" hidden>
          <div class="job-line"><span class="msg" data-role="jobmsg"></span><span class="mono" data-role="jobpct"></span></div>
          <div class="bar" data-role="bar"><i data-role="jobbar"></i></div>
        </div>
        <div class="notice" data-role="engine" hidden></div>
        <div class="card-actions" data-role="actions"></div>
      </article>`;
  }

  function actionsHTML(cap, context) {
    const install = cap.install || { state: "idle" };
    const busy = S.busy.has(cap.id);
    const id = esc(cap.id);
    if (!cap.engine || !cap.engine.present) {
      return `<a class="btn btn-ghost" href="${esc(cap.repo || "#")}" target="_blank" rel="noopener">Get the engine <span aria-hidden="true">↗</span></a>`;
    }
    let html = "";
    if (install.state === "running") {
      const label = cap.acquisition === "installer" ? "Installing" : "Downloading";
      html = `<button class="btn btn-primary" type="button" disabled>${label}…</button>`;
    } else if (!cap.ready) {
      const label = cap.acquisition === "installer" ? "Install model pack" : "Download model";
      const size = cap.acquisition === "installer" ? cap.size_bytes : cap.download_bytes;
      html = `<button class="btn btn-primary" type="button" data-action="install" data-id="${id}" ${busy ? "disabled" : ""}>${label}${size ? `<span class="btn-meta">${fmtBytes(size)}</span>` : ""}</button>`;
    } else if (cap.active) {
      const stop = (cap.processes || []).length
        ? `<button class="btn btn-ghost" type="button" data-action="stop" data-id="${id}" ${busy ? "disabled" : ""}>Stop</button>`
        : "";
      html = `<button class="btn btn-primary" type="button" data-action="open" data-id="${id}">Open</button>${stop}`;
    } else {
      html = `<button class="btn btn-primary" type="button" data-action="activate" data-id="${id}" ${busy ? "disabled" : ""}>Activate</button>`;
    }
    if (context === "dialog" && cap.active && cap.ui_url) {
      html += `<a class="btn btn-ghost" href="${esc(cap.ui_url)}" target="_blank" rel="noopener">Open in tab <span aria-hidden="true">↗</span></a>`;
    }
    return html;
  }

  function renderCards() {
    const el = $("cards");
    if (!S.caps.length) {
      el.innerHTML = `<div class="empty">No capability packs found in <code>packs/</code>.</div>`;
      return;
    }
    el.innerHTML = S.caps.map((cap, i) => cardMarkup(cap, i)).join("");
    S.caps.forEach(updateCard);
  }

  function updateCard(cap) {
    const card = document.querySelector(`.card[data-id="${CSS.escape(cap.id)}"]`);
    if (!card) return;
    const st = statusOf(cap);
    const badge = card.querySelector('[data-role="state"]');
    if (badge) {
      badge.className = `badge badge--${st.tone}`;
      setText(badge, st.label);
    }
    setText(card.querySelector('[data-role="packmeta"]'), artifactsMeta(cap));

    const install = cap.install || { state: "idle" };
    const job = card.querySelector('[data-role="job"]');
    const showJob = install.state === "running" || install.state === "failed";
    if (job) {
      job.hidden = !showJob;
      if (showJob) {
        const running = install.state === "running";
        setText(card.querySelector('[data-role="jobmsg"]'), running ? install.message || "Working…" : install.error || "Install failed");
        const pct = install.progress;
        const bar = card.querySelector('[data-role="bar"]');
        const fill = card.querySelector('[data-role="jobbar"]');
        const pctEl = card.querySelector('[data-role="jobpct"]');
        if (bar && fill) {
          if (running && pct === null) {
            bar.classList.add("indeterminate");
            fill.style.width = "";
            setText(pctEl, "");
          } else {
            bar.classList.remove("indeterminate");
            fill.style.width = `${pct === null ? 0 : Math.max(2, Math.round(pct * 100))}%`;
            setText(pctEl, pct === null ? "" : `${Math.round(pct * 100)}%`);
          }
        }
        job.classList.toggle("job--error", !running && install.state === "failed");
      }
    }

    const engineEl = card.querySelector('[data-role="engine"]');
    if (engineEl) {
      const missing = !cap.engine || !cap.engine.present;
      engineEl.hidden = !missing;
      if (missing) setHTML(engineEl, engineNotice(cap), `engine:${cap.id}:${cap.env || ""}:${cap.repo || ""}`);
    }

    const actions = card.querySelector('[data-role="actions"]');
    if (actions) {
      const sig = `${cap.id}|${st.tone}|${cap.ready}|${cap.active}|${install.state}|${S.busy.has(cap.id)}|${cap.download_bytes}|${cap.size_bytes}`;
      setHTML(actions, actionsHTML(cap, "card"), sig);
    }
  }

  /* ---------- rail ---------- */

  function renderRailList() {
    const el = $("railList");
    if (!el) return;
    el.innerHTML = S.caps
      .map(
        (cap) => `
        <button class="cap-row" type="button" data-action="cap" data-id="${esc(cap.id)}">
          <span class="cap-dot" aria-hidden="true"></span>
          <span class="cap-text">
            <span class="cap-name">${esc(cap.name)}</span>
            <span class="cap-state" data-role="railstate"></span>
          </span>
        </button>`
      )
      .join("");
  }

  function updateRail() {
    const shelf = $("railShelf");
    if (shelf) {
      shelf.classList.toggle("on", S.view === "shelf");
      if (S.view === "shelf") shelf.setAttribute("aria-current", "page");
      else shelf.removeAttribute("aria-current");
    }
    for (const [elId, views] of [
      ["railCases", ["cases", "case"]],
      ["railAgents", ["agents", "agent"]],
      ["railBriefings", ["briefings", "briefing"]],
      ["railEvaluations", ["evaluations", "evaluation"]],
    ]) {
      const el = $(elId);
      if (!el) continue;
      const on = views.includes(S.view);
      el.classList.toggle("on", on);
      if (on) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    }
    for (const cap of S.caps) {
      const row = document.querySelector(`.cap-row[data-id="${CSS.escape(cap.id)}"]`);
      if (!row) continue;
      const st = statusOf(cap);
      row.dataset.state = st.tone;
      setText(row.querySelector('[data-role="railstate"]'), st.label);
      const on = S.view === "reader" && S.readerId === cap.id;
      row.classList.toggle("on", on);
      if (on) row.setAttribute("aria-current", "page");
      else row.removeAttribute("aria-current");
    }
  }

  /* ---------- topbar & stats ---------- */

  function updateStats() {
    setText($("statCaps"), String(S.caps.length).padStart(2, "0"));
    setText($("statActive"), String(S.caps.filter((c) => c.active).length).padStart(2, "0"));
    const bytes = S.caps.reduce(
      (sum, c) => sum + (c.artifacts || []).reduce((n, a) => n + (a.state === "present" ? a.bytes || 0 : 0), 0),
      0
    );
    setText($("statDisk"), bytes ? fmtBytes(bytes) : "0 B");
  }

  function updateTopbar() {
    const back = $("backBtn");
    if (S.view === "reader") {
      const cap = capById(S.readerId);
      if (!cap) return;
      setText($("topTitle"), cap.name);
      if (back) back.hidden = false;
      const st = statusOf(cap);
      const busy = S.busy.has(cap.id);
      const stop = (cap.processes || []).length
        ? `<button class="btn btn-ghost btn-sm" type="button" data-action="stop" data-id="${esc(cap.id)}" ${busy ? "disabled" : ""}>Stop</button>`
        : "";
      const html =
        `<span class="badge badge--${st.tone}">${st.label}</span>` +
        (cap.ui_url ? `<a class="top-link" href="${esc(cap.ui_url)}" target="_blank" rel="noopener">Open in new tab <span aria-hidden="true">↗</span></a>` : "") +
        stop;
      setHTML($("topActions"), html, `top:${cap.id}:${st.tone}:${cap.active}:${busy}:${(cap.processes || []).length}`);
    } else {
      const titles = {
        cases: "Fieldbook", case: "Case", agents: "Agents", agent: "Agent",
        briefings: "Briefings", briefing: "Briefing",
      };
      setText($("topTitle"), titles[S.view] || "Shelf");
      if (back) back.hidden = true;
      setHTML($("topActions"), "", `top:${S.view}`);
    }
  }

  /* ---------- model-pack drawer ---------- */

  function artifactHTML(a) {
    const size = a.expected || a.bytes ? fmtBytes(a.expected || a.bytes) : "";
    const stateLabel =
      { present: "present", missing: "not on disk", partial: "partly downloaded", "wrong-size": "wrong size" }[a.state] || a.state;
    const hash = a.sha256 ? `sha256 ${esc(String(a.sha256).slice(0, 10))}…` : "no hash declared";
    return `<li class="artifact art--${esc(a.state)}">
      <span class="art-dot" aria-hidden="true"></span>
      <span class="art-info">
        <span class="art-label">${esc(a.label)}</span>
        <span class="art-sub">${esc(a.kind)} · ${esc(stateLabel)} · ${hash}</span>
      </span>
      <span class="art-size" title="${esc(stateLabel)}">${esc(size)}</span>
    </li>`;
  }

  function openDialog(id) {
    const cap = capById(id);
    if (!cap) return;
    S.dialogId = id;
    S.dialogJob = null;
    updateDialog();
    const dialog = $("packDialog");
    if (!dialog.open) {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
    }
    const jobId = (cap.install || {}).job_id;
    if (jobId) {
      fetchJob(jobId).then((job) => {
        if (S.dialogId === id && job) {
          S.dialogJob = job;
          updateDialog();
        }
      });
    }
  }

  function closeDialog() {
    const dialog = $("packDialog");
    S.dialogId = null;
    S.dialogJob = null;
    if (dialog.open) dialog.close();
  }

  async function fetchJob(jobId) {
    if (!jobId) return null;
    try {
      return await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    } catch {
      return null;
    }
  }

  function updateDialog() {
    const cap = capById(S.dialogId);
    const dialog = $("packDialog");
    if (!cap || !dialog) return;
    const install = cap.install || { state: "idle" };
    const st = statusOf(cap);
    const q = (role) => dialog.querySelector(`[data-role="${role}"]`);

    setText(q("packName"), cap.name);
    setText(q("packTag"), cap.tagline);
    setText(q("packKind"), cap.kind ? `${cap.kind} · model pack` : "Model pack");

    const stateEl = q("packState");
    stateEl.className = `badge badge--${st.tone}`;
    setText(stateEl, st.label);

    const files = cap.artifacts || [];
    const missing = files.filter((a) => a.required !== false && a.state !== "present").length;
    let note = "Ready to fetch. Nothing is downloaded in the background.";
    if (!cap.engine || !cap.engine.present) note = "The engine checkout is missing. The files below cannot be used until it is in place.";
    else if (install.state === "running") note = "Fetching and checking the pack. The card switches on by itself when it is ready.";
    else if (cap.active) note = "This reader is running. Every file below is on disk and verified.";
    else if (cap.ready) note = "Everything this reader needs is on disk and verified. Activate it below.";
    else if (install.state === "failed") note = "The last install did not finish. The error is above; retrying is safe.";
    else if (missing) note = `${missing} of ${files.length} files still to fetch. Each is checked against its size and sha256 on arrival.`;
    setText(q("packNote"), note);

    const jobEl = q("packJob");
    const showJob = install.state === "running" || install.state === "failed";
    if (jobEl) {
      jobEl.hidden = !showJob;
      if (showJob) {
        const running = install.state === "running";
        setText(q("packJobMsg"), running ? install.message || "Working…" : install.error || "Install failed");
        const pct = install.progress;
        const bar = q("packBar");
        const fill = q("packJobBar");
        const pctEl = q("packJobPct");
        if (bar && fill) {
          if (running && pct === null) {
            bar.classList.add("indeterminate");
            fill.style.width = "";
            setText(pctEl, "");
          } else {
            bar.classList.remove("indeterminate");
            fill.style.width = `${pct === null ? 0 : Math.max(2, Math.round(pct * 100))}%`;
            setText(pctEl, pct === null ? "" : `${Math.round(pct * 100)}%`);
          }
        }
        jobEl.classList.toggle("job--error", !running && install.state === "failed");
      }
    }

    setText(q("packReads"), cap.reads || "—");
    setText(q("packAnswers"), cap.answers || "—");

    const artEl = q("packArtifacts");
    if (artEl) {
      const html =
        files.map(artifactHTML).join("") ||
        `<li class="artifact"><span class="art-dot" aria-hidden="true"></span><span class="art-info"><span class="art-label">No files are declared for this pack.</span></span><span class="art-size"></span></li>`;
      setHTML(artEl, html, `art:${cap.id}:${files.map((a) => `${a.id}:${a.state}:${a.bytes}`).join(",")}`);
    }
    setText(
      q("packMeta"),
      artifactsMeta(cap) + (cap.download_bytes > 0 && install.state !== "running" ? ` · ${fmtBytes(cap.download_bytes)} to fetch` : "")
    );

    const engineEl = q("packEngine");
    if (engineEl) {
      const isMissing = !cap.engine || !cap.engine.present;
      engineEl.hidden = !isMissing;
      if (isMissing) setHTML(engineEl, engineNotice(cap), `engine:${cap.id}:${cap.env || ""}:${cap.repo || ""}`);
    }

    const logWrap = q("packLogWrap");
    if (logWrap) {
      const log = S.dialogJob && Array.isArray(S.dialogJob.log) ? S.dialogJob.log : [];
      const showLog = cap.acquisition === "installer" && log.length > 0;
      logWrap.hidden = !showLog;
      if (showLog) {
        const pre = q("packLog");
        const text = log.slice(-16).join("\n");
        if (pre && pre.textContent !== text) {
          pre.textContent = text;
          pre.scrollTop = pre.scrollHeight;
        }
      }
    }

    const actionsEl = q("packActions");
    if (actionsEl) {
      const sig = `dlg:${cap.id}:${st.tone}:${cap.ready}:${cap.active}:${install.state}:${S.busy.has(cap.id)}:${cap.download_bytes}:${cap.size_bytes}`;
      setHTML(actionsEl, actionsHTML(cap, "dialog"), sig);
    }

    const repoEl = q("packRepo");
    if (repoEl) {
      if (cap.repo) {
        repoEl.href = cap.repo;
        repoEl.hidden = false;
      } else {
        repoEl.hidden = true;
      }
    }
  }

  /* ---------- reader view & routing ---------- */

  function showReader(id) {
    const cap = capById(id);
    if (!cap || !cap.active) return false;
    if (S.dialogId) closeDialog();
    S.view = "reader";
    S.readerId = id;
    document.body.classList.add("reading");
    hideAllViews();
    $("readerView").hidden = false;
    updateRail();
    updateTopbar();
    const frame = $("readerFrame");
    if (S.readerSrc !== cap.ui_url) {
      S.readerSrc = cap.ui_url;
      $("readerLoading").hidden = false;
      frame.src = embedUrl(cap.ui_url);
    }
    $("scroll").scrollTop = 0;
    return true;
  }

  function showShelf(syncHash = true) {
    S.view = "shelf";
    S.readerId = null;
    document.body.classList.remove("reading");
    hideAllViews();
    $("shelfView").hidden = false;
    updateRail();
    updateTopbar();
    if (syncHash && location.hash && location.hash !== "#/") location.hash = "#/";
  }

  function route() {
    const hash = location.hash || "#/";
    let match = /^#\/cap\/([a-z0-9-]+)$/.exec(hash);
    if (match) {
      const id = match[1];
      const cap = capById(id);
      if (cap && cap.active && showReader(id)) return;
      showShelf(true);
      if (cap) openDialog(id);
      return;
    }
    if (hash === "#/cases") { openCasesView(); return; }
    match = /^#\/cases\/([a-z0-9-]+)$/.exec(hash);
    if (match) { openCaseView(match[1]); return; }
    if (hash === "#/agents") { openAgentsView(); return; }
    match = /^#\/agents\/([a-z0-9-]+)$/.exec(hash);
    if (match) { openAgentView(match[1]); return; }
    if (hash === "#/briefings") { openBriefingsView(); return; }
    match = /^#\/briefings\/(brief-[a-z0-9-]+)$/.exec(hash);
    if (match) { openBriefingView(match[1]); return; }
    if (hash === "#/evaluations") { openEvaluationsView(); return; }
    match = /^#\/evaluations\/(eval-[0-9a-f]{12})$/.exec(hash);
    if (match) { openEvaluationView(match[1]); return; }
    showShelf(false);
  }

  function openReader(id) {
    const target = `#/cap/${id}`;
    if (location.hash === target) route();
    else location.hash = target;
  }

  /* ---------- actions ---------- */

  async function onAction(action, id, el) {
    const workspaceActions = new Set([
      "toggle-new-case", "run-case", "cancel-case", "reload-agents", "install-curator",
      "install-evaluator", "cancel-model-job", "run-evaluation",
    ]);
    if (workspaceActions.has(action)) {
      try {
        if (action === "toggle-new-case") {
          const form = $("newCaseForm");
          if (form) {
            form.hidden = !form.hidden;
            if (!form.hidden) form.querySelector('input[name="title"]').focus();
          }
        } else if (action === "run-case") {
          if (!S.caseId) return;
          if (S.slot && S.slot.interactive && !window.confirm("This run needs the model slot. The open reader and its model will be stopped. Continue?")) {
            return;
          }
          const result = await api(`/api/cases/${encodeURIComponent(S.caseId)}/run`, { method: "POST", body: "{}" });
          toast(result.job_id ? "Analysis queued for the model slot." : "A run is already queued or running.");
          await refreshWorkspace();
        } else if (action === "cancel-case") {
          if (!S.caseId) return;
          await api(`/api/cases/${encodeURIComponent(S.caseId)}/cancel`, { method: "POST", body: "{}" });
          toast("Cancellation requested.");
          await refreshWorkspace();
        } else if (action === "reload-agents") {
          const result = await api("/api/agents/reload", { method: "POST", body: "{}" });
          toast(`Reloaded ${result.agents} agent${result.agents === 1 ? "" : "s"}.`);
          await refreshWorkspace();
        } else if (action === "install-curator" || action === "install-evaluator") {
          const role = action === "install-curator" ? "curator" : "evaluator";
          const block = (S.harness && (S.harness[role] || {})) || {};
          const modelId = block.display_model_id || block.model_id;
          if (!modelId) return;
          const result = await api(`/api/models/${encodeURIComponent(modelId)}/install`, { method: "POST", body: "{}" });
          toast(result.job_id ? `${role === "curator" ? "Curator" : "Evaluator"} model download started. Results stay facts-only until it is ready.` : (result.message || "Model already installed."));
          await refreshWorkspace();
        } else if (action === "run-evaluation") {
          if (!el) return;
          let target;
          if (el.dataset.targetType === "briefing") {
            if (!el.dataset.targetId) return;
            target = { type: "briefing", id: el.dataset.targetId };
          } else if (el.dataset.targetType === "case_report") {
            if (!el.dataset.caseId || !el.dataset.reportId) return;
            target = { type: "case_report", case_id: el.dataset.caseId, report_id: el.dataset.reportId };
          } else {
            return;
          }
          const result = await api("/api/evaluations", { method: "POST", body: JSON.stringify({ target }) });
          toast(result.job_id ? "Evaluation queued for the model slot." : "An evaluation is already queued or running.");
          await refreshWorkspace();
        } else if (action === "cancel-model-job") {
          const slot = S.slot || {};
          const target = (slot.queue && slot.queue[0] && slot.queue[0].job_id)
            || (slot.current && slot.current.kind === "job" ? slot.current.owner : null);
          if (!target) return;
          await api("/api/scheduler/cancel", { method: "POST", body: JSON.stringify({ job_id: target }) });
          toast("Cancellation requested.");
          await refreshWorkspace();
        }
      } catch (err) {
        toast(err.message || "Could not do that.");
      }
      return;
    }
    if (action === "pack") {
      openDialog(id);
      return;
    }
    if (action === "cap") {
      const cap = capById(id);
      if (!cap) return;
      if (cap.active) openReader(id);
      else openDialog(id);
      return;
    }
    if (action === "open") {
      const cap = capById(id);
      if (cap && cap.active) openReader(id);
      return;
    }
    const cap = capById(id);
    if (!cap || S.busy.has(id)) return;
    if (action !== "install" && action !== "activate" && action !== "stop") return;

    S.busy.add(id);
    updateCard(cap);
    updateTopbar();
    updateDialog();
    try {
      if (action === "install") {
        S.autoActivate.add(id);
        await api(`/api/capabilities/${encodeURIComponent(id)}/install`, { method: "POST" });
        toast("Fetching the model pack. This reader switches on when it is verified.");
      } else if (action === "activate") {
        await api(`/api/capabilities/${encodeURIComponent(id)}/activate`, { method: "POST" });
        await refresh();
        openReader(id);
      } else if (action === "stop") {
        const result = await api(`/api/capabilities/${encodeURIComponent(id)}/deactivate`, { method: "POST" });
        if (result.external_left_running) toast("Stop left a server Pinax did not start running.");
        if (S.readerId === id) showShelf(true);
      }
    } catch (err) {
      if (action === "install") S.autoActivate.delete(id);
      toast(err.message || "Something went wrong.");
    } finally {
      S.busy.delete(id);
      updateCard(cap);
      await refresh();
    }
  }

  async function autoActivate() {
    for (const cap of S.caps) {
      if (!S.autoActivate.has(cap.id)) continue;
      if (cap.install && cap.install.state === "failed") {
        S.autoActivate.delete(cap.id);
        continue;
      }
      if (!cap.ready) continue;
      // A capability without processes is already active once its files are
      // present. Open it directly instead of waiting for an activation call.
      if (cap.active) {
        S.autoActivate.delete(cap.id);
        if (S.dialogId === cap.id) closeDialog();
        openReader(cap.id);
        continue;
      }
      if (S.activating.has(cap.id)) continue;
      S.activating.add(cap.id);
      try {
        await api(`/api/capabilities/${encodeURIComponent(cap.id)}/activate`, { method: "POST" });
        S.autoActivate.delete(cap.id);
        if (S.dialogId === cap.id) closeDialog();
        await refresh();
        openReader(cap.id);
      } catch (e) {
        S.autoActivate.delete(cap.id);
        toast(e.message || "Could not activate the capability.");
      } finally {
        S.activating.delete(cap.id);
      }
    }
  }


  /* ---------- harness views: fieldbook, agents, briefings ---------- */

  function fmtTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  }

  function statusTone(status) {
    const s = String(status || "").toLowerCase();
    if (["complete", "reporting", "synthesised", "ok", "active", "ready", "pass"].includes(s)) return "ok";
    if (["failed", "error", "bad", "fail"].includes(s)) return "bad";
    if (["needs_attention", "needs_run", "stale", "partial", "refused", "facts-only", "deterministic-only", "running", "pending", "warn"].includes(s)) return "warn";
    return "idle";
  }

  function statusBadge(status) {
    const label = String(status || "unknown").replace(/_/g, " ");
    return `<span class="status-badge ${statusTone(status)}">${esc(label)}</span>`;
  }

  function hideAllViews() {
    for (const id of ["shelfView", "readerView", "casesView", "caseView", "agentsView", "agentView", "briefingsView", "briefingView", "evaluationsView", "evaluationView"]) {
      const el = $(id);
      if (el) el.hidden = true;
    }
  }

  function showWorkspace(view) {
    S.view = view;
    S.readerId = null;
    document.body.classList.remove("reading");
    hideAllViews();
    const el = $(`${view}View`);
    if (el) el.hidden = false;
    updateRail();
    updateTopbar();
    $("scroll").scrollTop = 0;
  }

  function renderSlot(slot) {
    const bar = $("slotBar");
    if (!bar) return;
    if (!slot || !slot.busy) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    bar.classList.add("is-busy");
    const cur = slot.current || {};
    let text;
    if (cur.kind === "reader") text = `Model slot held by the open reader: ${cur.label || cur.owner}`;
    else text = `Model slot: ${cur.label || cur.owner || "running"}`;
    if (slot.queued) {
      const next = (slot.queue || []).slice(0, 2).map((q) => q.label).join(", ");
      text += ` · ${slot.queued} queued (${next})`;
    }
    setText($("slotText"), text);
    const cancel = $("slotCancel");
    if (cancel) {
      const canCancel = Boolean(slot.queued || (cur.kind === "job" && cur.job_kind === "case"));
      cancel.hidden = !canCancel;
      setText(cancel, slot.queued ? "Cancel queued job" : "Cancel run");
    }
  }

  function evidenceHTML(evidence, ids) {
    if (!Array.isArray(ids) || !ids.length) return "";
    const items = ids.map((id) => {
      const ev = (evidence || {})[id];
      const text = ev ? (ev.text || ev.label || id) : "evidence record not included in this packet";
      return `<li><code>${esc(id)}</code> — ${esc(text)}</li>`;
    }).join("");
    return `<details class="evidence"><summary>Why — ${ids.length} cited source${ids.length === 1 ? "" : "s"}</summary><ul>${items}</ul></details>`;
  }

  function synthesisHTML(syn, evidence) {
    if (!syn) return `<p class="empty">No synthesis yet.</p>`;
    const status = syn.status || "unknown";
    let html = `<div class="report-status">${statusBadge(status)}`
      + (syn.model ? `<span class="pill">${esc(syn.model)}</span>` : "")
      + (syn.prompt ? `<span class="pill">${esc(syn.prompt)}</span>` : "")
      + (syn.reason ? `<span class="reason">${esc(syn.reason)}</span>` : "")
      + `</div>`;
    if (syn.summary && syn.summary.text) {
      html += `<div class="report-block"><h4>Summary</h4><p class="report-summary">${esc(syn.summary.text)}</p>${evidenceHTML(evidence, syn.summary.evidence)}</div>`;
    }
    if (Array.isArray(syn.observations) && syn.observations.length) {
      html += `<div class="report-block"><h4>Observations</h4>${syn.observations.map((o) =>
        `<div class="finding"><p>${esc(o.text)}</p>${evidenceHTML(evidence, o.evidence)}</div>`).join("")}</div>`;
    }
    if (Array.isArray(syn.findings) && syn.findings.length) {
      html += `<div class="report-block"><h4>Findings</h4>${syn.findings.map((f) =>
        `<div class="finding"><b>${esc(f.title || "Finding")}${f.confidence ? `<span class="confidence">${esc(f.confidence)}</span>` : ""}</b><p>${esc(f.text)}</p>${evidenceHTML(evidence, f.evidence)}</div>`).join("")}</div>`;
    }
    if (Array.isArray(syn.actions) && syn.actions.length) {
      html += `<div class="report-block"><h4>Actions</h4>${syn.actions.map((a) =>
        `<div class="finding"><p>${esc(a.text)}${a.when ? ` <span class="confidence">${esc(a.when)}</span>` : ""}</p>${evidenceHTML(evidence, a.evidence)}</div>`).join("")}</div>`;
    }
    if (Array.isArray(syn.open_questions) && syn.open_questions.length) {
      html += `<div class="report-block"><h4>Open questions</h4><ul class="report-list">${syn.open_questions.map((q) =>
        `<li>${esc(q.text)}${evidenceHTML(evidence, q.evidence)}</li>`).join("")}</ul></div>`;
    }
    if (!syn.summary && !(syn.observations || []).length && !(syn.findings || []).length
        && !(syn.actions || []).length && !(syn.open_questions || []).length) {
      html += `<p class="empty">No model synthesis was kept. The computed material above is still complete.</p>`;
    }
    return html;
  }

  /* ---------- fieldbook: list ---------- */

  async function loadCases() {
    const data = await api("/api/cases");
    const cases = data.cases || [];
    const html = cases.length
      ? cases.map((c) => `<a class="list-card" href="#/cases/${esc(c.id)}">
          <div class="card-top"><span class="pill">${esc(c.id)}</span>${statusBadge(c.status)}</div>
          <h3>${esc(c.title || "Untitled case")}</h3>
          <p>${[c.grower, c.site, c.crop].filter(Boolean).map(esc).join(" · ") || "No grower or site recorded"}</p>
          <p class="meta">${c.items} data point${c.items === 1 ? "" : "s"} · updated ${esc(fmtTime(c.updated_at))}</p>
        </a>`).join("")
      : `<div class="empty">No cases yet. A case holds everything collected about one patch of ground: photos, soil tests, weather, satellite readings and notes.</div>`;
    setHTML($("caseList"), html, `cases:${cases.map((c) => `${c.id}:${c.status}:${c.updated_at}:${c.items}`).join(",")}`);
  }

  /* ---------- fieldbook: case ---------- */

  function itemSummary(item) {
    const data = item.data || {};
    if (item.kind === "note" || item.kind === "question") return data.text || "";
    const parts = [];
    for (const [key, value] of Object.entries(data)) {
      if (value === null || value === undefined || value === "") continue;
      if (key === "answers" || typeof value === "object") {
        parts.push(`${key}: ${JSON.stringify(value).slice(0, 160)}`);
      } else {
        parts.push(`${key}: ${String(value).slice(0, 160)}`);
      }
    }
    return parts.join(" · ");
  }

  function itemCardHTML(caseId, item) {
    const photo = item.kind === "weed_photo" || item.kind === "leaf_photo";
    const src = photo && item.files && item.files.length
      ? `/api/cases/${encodeURIComponent(caseId)}/items/${encodeURIComponent(item.id)}/files/0`
      : "";
    return `<article class="item-card">
      <div class="item-head">
        <span class="pill">${esc(item.kind.replace(/_/g, " "))}</span>
        <b>${esc(item.label || item.kind)}</b>
        <span class="item-meta">${esc(fmtTime(item.captured_at || item.added_at))}</span>
      </div>
      <div class="item-body">
        ${item.notes ? `<div>${esc(item.notes)}</div>` : ""}
        ${itemSummary(item) ? `<div>${esc(itemSummary(item))}</div>` : ""}
        ${(item.files || []).map((f) => `<div class="item-meta">${esc(f.name)} · ${esc(f.mime)} · ${esc(fmtBytes(f.bytes))}</div>`).join("")}
        ${src ? `<img class="item-thumb" loading="lazy" alt="${esc(item.label || item.kind)}" src="${src}">` : ""}
      </div>
    </article>`;
  }

  function fmtSoilNumber(value) {
    const n = Number(value);
    return Number.isFinite(n) ? String(Math.round(n * 100) / 100) : String(value);
  }

  function findingExtraHTML(f) {
    const data = f.data || {};
    const parts = [];
    if (Array.isArray(data.program) && data.program.length) {
      const rows = data.program.map((line) => {
        const kg = line.kg_ha !== undefined && line.kg_ha !== null ? `${esc(fmtSoilNumber(line.kg_ha))} kg/ha` : "—";
        const extra = [];
        if (line.capped) extra.push("capped");
        if (Number(line.deferred_ppm) > 0) extra.push(`deferred ${esc(fmtSoilNumber(line.deferred_ppm))} ppm`);
        return `<li><b>${esc(line.product || line.element || "Product")}</b> — ${kg}${extra.length ? ` (${extra.join(" · ")})` : ""}</li>`;
      }).join("");
      parts.push(`<details class="evidence"><summary>Amendment program — ${data.program.length} line${data.program.length === 1 ? "" : "s"}</summary><ul class="report-list">${rows}</ul></details>`);
    }
    if (data.rule_text && typeof data.rule_text === "object" && !Array.isArray(data.rule_text)) {
      const entries = Object.entries(data.rule_text);
      if (entries.length) {
        const rows = entries.map(([code, text]) => `<li><code>${esc(code)}</code> — ${esc(text)}</li>`).join("");
        parts.push(`<details class="evidence"><summary>Rule wording — ${entries.length} code${entries.length === 1 ? "" : "s"}</summary><ul class="report-list">${rows}</ul></details>`);
      }
    } else if (Array.isArray(data.rule_codes) && data.rule_codes.length) {
      parts.push(`<p class="item-meta">Rule codes: ${esc(data.rule_codes.join(", "))}</p>`);
    }
    if (data.ideal_ppm && typeof data.ideal_ppm === "object" && !Array.isArray(data.ideal_ppm)) {
      const entries = Object.entries(data.ideal_ppm);
      if (entries.length) {
        const rows = entries.map(([element, value]) => `<li><b>${esc(element)}</b> — ${esc(fmtSoilNumber(value))} ppm</li>`).join("");
        parts.push(`<details class="evidence"><summary>Ideal targets — ${entries.length}</summary><ul class="report-list">${rows}</ul></details>`);
      }
    }
    if (data.verify && data.verify.status) {
      parts.push(`<p class="item-meta">Arithmetic gate: ${esc(data.verify.status)} (${esc(String(data.verify.checks ?? 0))} check${Number(data.verify.checks) === 1 ? "" : "s"})</p>`);
    }
    if (data.refusal_code) {
      parts.push(`<p class="item-meta">Refusal: <code>${esc(data.refusal_code)}</code>${data.where ? ` at ${esc(String(data.where))}` : ""}</p>`);
    }
    return parts.join("");
  }

  function runHTML(run) {
    if (!run) return "";
    const findings = (run.findings || []).map((f) => `<div class="finding">
        <b>${esc(f.title || "Finding")}</b>
        <p>${esc(f.text || "")}</p>
        ${findingExtraHTML(f)}
      </div>`).join("");
    const errors = (run.errors || []).map((e) => `<div class="finding"><b>Item error</b><p>${esc(e.message || "")}</p></div>`).join("");
    return `<article class="result-run">
      <header>
        <h4>${esc(run.stage_name || run.stage_id)}</h4>
        ${statusBadge(run.status)}
        <span class="item-meta">${esc(run.agent)} · ${run.latency_s !== undefined ? `${esc(String(run.latency_s))}s` : ""} · ${esc(fmtTime(run.finished_at))}</span>
      </header>
      ${run.error ? `<div class="finding"><b>Error</b><p>${esc(run.error)}</p></div>` : ""}
      ${findings}
      ${errors}
      ${!findings && !errors && !run.error ? `<p class="empty">No findings returned.</p>` : ""}
    </article>`;
  }

  function renderCase(data) {
    setText($("caseTitle"), data.title || "Untitled case");
    setText($("caseMeta"), [data.grower, data.site, data.crop, data.lat !== undefined && data.lon !== undefined ? `${data.lat}, ${data.lon}` : ""].filter(Boolean).join(" · ") || "No grower or site recorded");
    const st = $("caseStatus");
    if (st) {
      st.className = `badge badge--${statusTone(data.status)}`;
      setText(st, String(data.status || "").replace(/_/g, " "));
    }
    const items = data.items || [];
    setText($("caseItemCount"), `${items.length} item${items.length === 1 ? "" : "s"}`);
    setHTML($("caseItems"), items.length
      ? items.map((item) => itemCardHTML(data.id, item)).join("")
      : `<div class="empty">Nothing collected yet. Add a photo, a soil test, weather, satellite readings, a note or a standards question below.</div>`,
      `items:${data.id}:${data.revision}:${items.map((i) => i.id).join(",")}`);

    const plan = data.plan || [];
    const latest = data.latest_runs || {};
    let stages = "";
    plan.forEach((entry, index) => {
      const run = latest[entry.stage.id];
      const label = run ? run.status : (data.status === "running" ? "pending" : "pending");
      const model = entry.model ? `${entry.model.name}${entry.model.version ? ` · ${entry.model.version}` : ""}` : "";
      stages += `<div class="stage-row">
        <span class="stage-no">${String(index + 1).padStart(2, "0")}</span>
        <div class="stage-body">
          <b>${esc(entry.stage.name)}</b>
          <span>${esc(entry.agent_name || entry.agent)} · ${esc(entry.stage.handler)} · ${entry.item_ids.length} item${entry.item_ids.length === 1 ? "" : "s"}${model ? ` · ${esc(model)}` : ""}</span>
          ${run && run.error ? `<span class="stage-note">${esc(run.error)}</span>` : ""}
        </div>
        ${statusBadge(run ? run.status : (data.status === "running" ? "pending" : "pending"))}
      </div>`;
    });
    const report = data.latest_report_data;
    const syn = report && report.synthesis;
    stages += `<div class="stage-row">
      <span class="stage-no">${String(plan.length + 1).padStart(2, "0")}</span>
      <div class="stage-body">
        <b>Field synthesis</b>
        <span>${esc((syn && syn.model) || "MiniCPM5-2B curator")} · writes the field report from the collected evidence</span>
      </div>
      ${statusBadge(syn ? syn.status : "pending")}
    </div>`;
    if (!plan.length && items.length) {
      stages = `<p class="stage-note">No model stages match these data points yet. The curator will synthesise from what is collected${data.status === "running" ? "" : " once you run the analysis"}.</p>` + stages;
    }
    if (!items.length) stages = `<div class="empty">Add at least one data point to plan an analysis.</div>`;
    setHTML($("caseStages"), stages, `plan:${data.id}:${data.revision}:${data.status}:${plan.map((p) => `${p.stage.id}:${(latest[p.stage.id] || {}).id || ""}`).join(",")}:${syn ? syn.status + ":" + (syn.reason || "") : ""}`);

    let results = "";
    plan.forEach((entry) => {
      const run = latest[entry.stage.id];
      if (run) results += runHTML(run);
    });
    const planStageIds = new Set(plan.map((p) => p.stage.id));
    for (const run of Object.values(latest)) {
      if (!planStageIds.has(run.stage_id)) results += runHTML(run);
    }
    setHTML($("caseResults"), results || `<div class="empty">No stage results yet. Run the analysis to start the first stage.</div>`,
      `runs:${data.id}:${Object.values(latest).map((r) => `${r.id}:${r.status}:${r.finished_at}`).join(",")}`);
    setText($("caseResultMeta"), Object.keys(latest).length ? `${Object.keys(latest).length} stage${Object.keys(latest).length === 1 ? "" : "s"} run` : "");

    let reportHTML;
    if (!report) {
      reportHTML = `<div class="empty">No field report yet. Run the analysis; the report will appear here with its evidence linked.</div>`;
    } else {
      reportHTML = synthesisHTML(syn, report.evidence || {})
        + `<p class="item-meta">Report ${esc(report.id)} · ${esc(fmtTime(report.generated_at))}</p>`;
    }
    setHTML($("caseReport"), reportHTML, `report:${data.id}:${report ? `${report.id}:${(syn || {}).status}:${(syn || {}).reason || ""}` : "none"}`);

    const runBtn = $("runCaseBtn");
    const cancelBtn = $("cancelCaseBtn");
    if (runBtn) {
      runBtn.disabled = !items.length || data.status === "running";
      setText(runBtn, data.status === "running" ? "Running…" : "Run analysis");
    }
    if (cancelBtn) cancelBtn.disabled = data.status !== "running";
  }

  async function refreshCaseData() {
    if (!S.caseId) return;
    const data = await api(`/api/cases/${encodeURIComponent(S.caseId)}`);
    S.caseData = data;
    renderCase(data);
    const report = data.latest_report_data || null;
    let evaluations = [];
    if (report) {
      try {
        const result = await api(`/api/evaluations?target_type=case_report&target_id=${encodeURIComponent(report.id)}`);
        evaluations = result.evaluations || [];
      } catch {
        evaluations = [];
      }
    }
    S.caseEvaluations = evaluations;
    renderCaseEvaluations(data, report, evaluations);
  }

  /* ---------- item form ---------- */

  function renderItemKindFields() {
    const kind = ($("itemKind") && $("itemKind").value) || "weed_photo";
    const host = $("itemKindFields");
    const fileHint = $("itemFileHint");
    if (!host) return;
    let html = "";
    if (kind === "weed_photo") {
      html = `<label class="field"><span>Region</span><input name="region" maxlength="80" placeholder="Australia"></label>`;
      if (fileHint) fileHint.textContent = "JPEG, PNG or WebP — required";
    } else if (kind === "leaf_photo") {
      html = `<label class="field"><span>Crop</span><input name="crop" maxlength="60" placeholder="tomato"></label>
        <label class="field"><span>Questionnaire answers (JSON, optional)</span><input name="answers" placeholder='{"leaf_age": "old"}'></label>`;
      if (fileHint) fileHint.textContent = "JPEG, PNG or WebP — required";
    } else if (kind === "soil_test") {
      html = `<label class="field"><span>pH</span><input name="ph" type="number" step="any"></label>
        <label class="field"><span>EC</span><input name="ec" type="number" step="any"></label>
        <label class="field"><span>Organic matter %</span><input name="organic_matter" type="number" step="any"></label>
        <label class="field"><span>Nitrate</span><input name="nitrate" type="number" step="any"></label>
        <label class="field"><span>Phosphorus</span><input name="phosphorus" type="number" step="any"></label>
        <label class="field"><span>Potassium</span><input name="potassium" type="number" step="any"></label>
        <label class="field"><span>Lab / method</span><input name="lab" maxlength="120"></label>
        <p class="panel-note wide">Attach the lab certificate as <b>.xlsx</b> or a text-layer <b>.pdf</b>; a scan or photo needs the operator transcription as canonical CSV in the notes. Numeric fields alone are kept as evidence and produce a refusal finding (no certificate).</p>`;
      if (fileHint) fileHint.textContent = "Soil certificate (.xlsx or text-layer .pdf); scan needs transcription CSV in notes";
    } else if (kind === "weather") {
      html = `<label class="field"><span>Period</span><input name="period" placeholder="last 14 days"></label>
        <label class="field"><span>Rainfall (mm)</span><input name="rainfall_mm" type="number" step="any"></label>
        <label class="field"><span>Min temp (°C)</span><input name="temp_min_c" type="number" step="any"></label>
        <label class="field"><span>Max temp (°C)</span><input name="temp_max_c" type="number" step="any"></label>
        <label class="field"><span>Source</span><input name="source" maxlength="120" placeholder="station / manual"></label>`;
      if (fileHint) fileHint.textContent = "Optional CSV or JSON";
    } else if (kind === "satellite") {
      html = `<label class="field"><span>Date / period</span><input name="date" placeholder="2026-12-20"></label>
        <label class="field"><span>NDVI</span><input name="ndvi" type="number" step="any"></label>
        <label class="field"><span>Source</span><input name="source" maxlength="120" placeholder="Sentinel-2"></label>`;
      if (fileHint) fileHint.textContent = "Optional image or JSON";
    } else if (kind === "note") {
      html = `<label class="field wide"><span>Note</span><textarea name="text" rows="3" maxlength="4000" required></textarea></label>`;
      if (fileHint) fileHint.textContent = "Optional attachment";
    } else if (kind === "question") {
      html = `<label class="field wide"><span>Question</span><textarea name="text" rows="3" maxlength="2000" required></textarea></label>
        <label class="field"><span>Country</span><input name="country" maxlength="2" value="au" placeholder="au"></label>`;
      if (fileHint) fileHint.textContent = "Optional attachment";
    }
    host.innerHTML = html;
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error("could not read the file"));
      reader.onload = () => {
        const text = String(reader.result || "");
        resolve(text.includes(",") ? text.split(",", 2)[1] : text);
      };
      reader.readAsDataURL(file);
    });
  }

  async function collectItemPayload() {
    const kind = $("itemKind").value;
    const data = {};
    const host = $("itemKindFields");
    const read = (name) => {
      const el = host.querySelector(`[name="${name}"]`);
      return el ? el.value.trim() : "";
    };
    const addNumber = (name, key) => {
      const value = read(name);
      if (value !== "") {
        const n = Number(value);
        if (!Number.isFinite(n)) throw new Error(`${name} must be a number`);
        data[key || name] = n;
      }
    };
    if (kind === "weed_photo") {
      const region = read("region");
      if (region) data.region = region;
    } else if (kind === "leaf_photo") {
      const crop = read("crop");
      if (crop) data.crop = crop;
      const answers = read("answers");
      if (answers) {
        try { data.answers = JSON.parse(answers); } catch { throw new Error("questionnaire answers must be valid JSON"); }
      }
    } else if (kind === "soil_test") {
      for (const name of ["ph", "ec", "organic_matter", "nitrate", "phosphorus", "potassium"]) addNumber(name, name);
      const lab = read("lab");
      if (lab) data.lab = lab;
    } else if (kind === "weather") {
      const period = read("period");
      if (period) data.period = period;
      for (const name of ["rainfall_mm", "temp_min_c", "temp_max_c"]) addNumber(name, name);
      const source = read("source");
      if (source) data.source = source;
    } else if (kind === "satellite") {
      const date = read("date");
      if (date) data.date = date;
      const ndvi = read("ndvi");
      if (ndvi !== "") addNumber("ndvi", "ndvi");
      const source = read("source");
      if (source) data.source = source;
    } else if (kind === "note") {
      data.text = read("text");
      if (!data.text) throw new Error("write a note first");
    } else if (kind === "question") {
      data.text = read("text");
      if (!data.text) throw new Error("write a question first");
      const country = read("country").toLowerCase();
      if (country) data.country = country;
    }
    const fileInput = $("itemFile");
    const files = [];
    if (fileInput && fileInput.files && fileInput.files[0]) {
      const file = fileInput.files[0];
      files.push({ name: file.name, content_b64: await readFileBase64(file) });
    } else if (kind === "weed_photo" || kind === "leaf_photo") {
      throw new Error("choose a photo for this data point");
    }
    const form = $("itemForm");
    const label = form.elements.label.value.trim();
    const notes = form.elements.notes.value.trim();
    const payload = { kind, data, files };
    if (label) payload.label = label;
    if (notes) payload.notes = notes;
    return payload;
  }

  /* ---------- agents ---------- */

  function availabilityByRoleHTML(model) {
    const byRole = (model && model.available_by_role) || {};
    const entries = Object.entries(byRole);
    if (!entries.length) return "";
    return `<div class="role-availability">${entries.map(([role, state]) => {
      const reason = state.available ? (state.detail || "available") : (state.detail || state.reason || "unavailable");
      return `<span class="pill" title="${esc(reason)}">${esc(role)}: ${state.available ? "eligible" : esc(state.reason || "blocked")}</span>`;
    }).join(" ")}</div>`;
  }

  function rolePanelHTML(role, block, remoteRoles) {
    const label = role === "curator" ? "Curator" : "Evaluator";
    const model = block && block.model;
    const remote = Boolean(model && model.provider === "openai-compatible");
    const selected = Boolean(block && block.selected && block.model_id);
    let tone = "idle";
    let state = "no model selected";
    if (block && block.override && block.override.rejected) {
      tone = "bad";
      state = "override rejected";
    } else if (selected && block.available) {
      tone = "ok";
      state = remote ? "remote provider ready" : "local model ready";
    } else if (selected) {
      tone = "warn";
      state = "selected but unavailable";
    } else if (block && block.configured) {
      tone = "warn";
      state = "not selected";
    }
    let html = `<div class="role-panel" data-role="${esc(role)}">
      <div class="sec-head"><h4>${label}</h4><span class="status-badge ${tone}">${esc(state)}</span></div>`;
    if (block && block.override && block.override.rejected) {
      html += `<p class="notice warn"><b>Override rejected:</b> ${esc(block.override.requested || "")} — ${esc(block.override.reason || "not eligible")}. This role has no model; Pinax does not fall back.</p>`;
    }
    if (model) {
      html += `<p><b>${esc(model.name)}</b> · ${esc(model.family)}${model.version ? ` · ${esc(model.version)}` : ""} · ${esc(model.provider === "openai-compatible" ? "remote provider" : (model.quantization || "local"))}${model.memory_mb ? ` · ~${esc(String(model.memory_mb))} MB` : ""}</p>`;
      html += `<p class="item-meta">Roles: ${esc((model.roles || []).join(", ") || "curator")} · priority ${esc(String(model.priority ?? 0))}${model.prestaged ? " · prestaged weights" : ""}</p>`;
      html += availabilityByRoleHTML(model);
      if (remote) {
        html += `<p class="panel-note"><span class="pill">remote provider</span> Location: <code>${esc(model.api || "")}</code>. While selected, evidence packets and candidate blocks are sent to this endpoint. Raw case photos and uploaded files are not included. Configure the API key in <code>${esc(model.api_key_env || "the provider env var")}</code>.</p>`;
      } else {
        html += `<p class="panel-note">Location: <code>${esc(model.api || "")}</code>. ${model.prestaged ? "Weights are staged explicitly; " : ""}Pinax starts a managed model only for its stage and stops it afterwards.</p>`;
        if (!model.installed) {
          const missing = model.missing || [];
          html += `<p class="item-meta">Missing: ${esc(missing.slice(0, 4).join(", ") || "files")}${missing.length > 4 ? ` (+${missing.length - 4} more)` : ""}</p>`;
          html += `<button class="btn btn-primary btn-sm" type="button" data-action="install-${esc(role)}">${model.prestaged ? "Staging instructions" : "Install " + label.toLowerCase() + " model"}</button>`;
        }
      }
    } else {
      html += `<p class="empty">No ${esc(label.toLowerCase())} model is declared or available. This role gets no model and its work degrades honestly to deterministic facts.</p>`;
    }
    if (block && block.selection) html += `<p class="item-meta">Selection: ${esc(block.selection)}</p>`;
    if (block && block.model_id) html += `<p class="item-meta">Selected model id: <code>${esc(block.model_id)}</code></p>`;
    if (block && Array.isArray(block.skipped) && block.skipped.length) {
      html += `<details class="evidence"><summary>Skipped candidates (${block.skipped.length})</summary><ul>${block.skipped.map((sk) => `<li><code>${esc(sk.model_id || sk.id || "")}</code> — ${esc(sk.reason || "skipped")}: ${esc(sk.detail || "")}</li>`).join("")}</ul></details>`;
    }
    html += `</div>`;
    return html;
  }

  function roleBlockFromLegacy(harness, role) {
    if (role === "evaluator" && harness.evaluator) return harness.evaluator;
    if (role === "curator" && harness.curator) return harness.curator;
    if (role === "curator") {
      return {
        role, model_id: harness.model_id, display_model_id: harness.model_id, model: harness.model,
        selected: Boolean(harness.model_id), configured: Boolean(harness.configured), installed: harness.installed,
        available: harness.available, selection: harness.selection, skipped: harness.skipped || [], override: harness.override || null,
      };
    }
    return {
      role, model_id: harness.evaluator_model_id || null, display_model_id: harness.evaluator_display_model_id || null,
      model: harness.evaluator_model || null, selected: Boolean(harness.evaluator_model_id),
      configured: Boolean(harness.evaluator_model), installed: Boolean(harness.evaluator_model && harness.evaluator_model.installed),
      available: Boolean(harness.evaluator_available), selection: harness.evaluator_selection || "",
      skipped: harness.evaluator_skipped || [], override: harness.evaluator_override || null,
    };
  }

  function renderHarness(harness) {
    const el = $("harnessStatus");
    if (!el) return;
    if (!harness) {
      setHTML(el, `<p class="empty">Could not read the harness status.</p>`, "harness:none");
      return;
    }
    const remoteRoles = Array.isArray(harness.remote_roles) ? harness.remote_roles : [];
    const curator = roleBlockFromLegacy(harness, "curator");
    const evaluator = roleBlockFromLegacy(harness, "evaluator");
    const anyRemoteSelected = [curator, evaluator].some((b) => b.model_id && b.model && b.model.provider === "openai-compatible");
    let html = `<div class="sec-head"><h3>Model roles &amp; egress policy</h3><span class="badge badge--${remoteRoles.length ? "warn" : "ok"}">${remoteRoles.length ? `remote roles: ${esc(remoteRoles.join(", "))}` : "local-only policy"}</span></div>`;
    html += `<p class="panel-note"><code>PINAX_REMOTE_ROLES</code> is ${remoteRoles.length ? `set to <b>${esc(remoteRoles.join(","))}</b>` : "<b>empty</b>"}. A remote provider is eligible only for a role listed there and only when its API-key variable is set; overrides cannot bypass this gate. Empty means 100% local.</p>`;
    if (anyRemoteSelected) {
      html += `<p class="notice warn"><b>Remote egress is active.</b> The selected remote role sends its evidence packet (and, for the evaluator, the candidate blocks and deterministic metrics) to the provider endpoint. It never includes case photos or raw uploaded files.</p>`;
    }
    html += rolePanelHTML("curator", curator, remoteRoles);
    html += rolePanelHTML("evaluator", evaluator, remoteRoles);
    const sig = JSON.stringify([harness.remote_roles || [], curator, evaluator, harness.prompts || {}]);
    setHTML(el, html, `harness:${sig}`);
  }

  function renderAgentList(agents) {
    const el = $("agentList");
    if (!el) return;
    const html = agents.length
      ? agents.map((a) => {
          const model = a.model || {};
          const last = a.last_report;
          return `<a class="list-card" href="#/agents/${esc(a.id)}">
            <div class="card-top"><span class="pill">${esc(a.id)}</span>${statusBadge(a.status)}</div>
            <h3>${esc(a.name)}</h3>
            <p>${esc(model.name || "")}${model.version ? ` · ${esc(model.version)}` : ""}${model.quantization ? ` · ${esc(model.quantization)}` : ""}</p>
            <p class="meta">${a.report_count || 0} report${a.report_count === 1 ? "" : "s"} · ${last ? `last ${esc(fmtTime(last.received_at))}` : "never reported"}</p>
            ${last ? `<p class="meta">${esc(last.summary || "")}</p>` : ""}
          </a>`;
        }).join("")
      : `<div class="empty">No agents are registered. Add <code>agents/&lt;id&gt;/agent.json</code> and reload.</div>`;
    setHTML(el, html, `agents:${agents.map((a) => `${a.id}:${a.status}:${a.report_count}:${a.last_report ? a.last_report.id : ""}`).join(",")}`);
  }

  async function loadAgentsData() {
    const [agents, harness] = await Promise.all([api("/api/agents"), api("/api/harness")]);
    S.agents = agents.agents || [];
    S.harness = harness;
    renderHarness(harness);
    renderAgentList(S.agents);
  }

  function reportBlock(r) {
    const metrics = r.metrics && Object.keys(r.metrics).length
      ? `<div class="metric-grid">${Object.entries(r.metrics).map(([k, v]) =>
          `<div class="metric"><b>${esc(String(v))}</b><span>${esc(k)}</span></div>`).join("")}</div>` : "";
    const errors = (r.errors || []).map((e) => `<div class="finding"><b>${esc(e.code)}</b><p>${esc(e.message || "")}${e.count > 1 ? ` ×${esc(String(e.count))}` : ""}</p></div>`).join("");
    return `<article class="result-run">
      <header><h4>${esc(r.kind)}</h4>${r.outcome ? statusBadge(r.outcome) : ""}<span class="item-meta">${esc(r.id)} · ${esc(fmtTime(r.received_at))}</span></header>
      <p>${esc(r.summary || "")}</p>
      ${metrics}${errors}
      ${r.details ? `<details class="evidence"><summary>Details</summary><pre>${esc(JSON.stringify(r.details, null, 2))}</pre></details>` : ""}
    </article>`;
  }

  async function loadAgentData() {
    if (!S.agentId) return;
    const id = encodeURIComponent(S.agentId);
    const [agent, reports, feedback] = await Promise.all([
      api(`/api/agents/${id}`),
      api(`/api/agents/${id}/reports?limit=20`),
      api(`/api/agents/${id}/feedback`),
    ]);
    setText($("agentTitle"), agent.name || agent.id);
    setText($("agentMeta"), [agent.model && `${agent.model.name}${agent.model.version ? ` · ${agent.model.version}` : ""}`, agent.pack ? `pack: ${agent.pack}` : "", agent.description].filter(Boolean).join(" · "));
    const st = $("agentStatus");
    if (st) {
      st.className = `badge badge--${statusTone(agent.status)}`;
      setText(st, String(agent.status || "unknown").replace(/_/g, " "));
    }
    setHTML($("agentReports"), (reports.reports || []).length
      ? reports.reports.map(reportBlock).join("")
      : `<div class="empty">No reports yet. A stage run reports automatically; an engine can also POST to <code>/api/agents/${esc(agent.id)}/reports</code>.</div>`,
      `agentreports:${agent.id}:${(reports.reports || []).map((r) => r.id).join(",")}`);
    setHTML($("agentFeedback"), (feedback.feedback || []).length
      ? feedback.feedback.map((f) => `<article class="feedback-card">
          <b>${esc(f.id)}</b>${f.confidence ? ` <span class="pill">${esc(f.confidence)}</span>` : ""}
          <p>${esc(f.text)}</p>
          <p class="item-meta">From <a href="#/briefings/${esc(f.briefing_id)}">${esc(f.briefing_id)}</a> · cites ${esc((f.evidence || []).join(", "))}</p>
        </article>`).join("")
      : `<div class="empty">No feedback yet. Generate a briefing after agents have reported.</div>`,
      `agentfeedback:${agent.id}:${(feedback.feedback || []).map((f) => f.id).join(",")}`);
  }

  /* ---------- briefings ---------- */

  async function loadBriefings() {
    const data = await api("/api/briefings");
    const briefings = data.briefings || [];
    const html = briefings.length
      ? briefings.map((b) => `<a class="list-card" href="#/briefings/${esc(b.id)}">
          <div class="card-top"><span class="pill">${esc(b.id)}</span>${statusBadge(b.status)}</div>
          <h3>${esc(fmtTime(b.generated_at))}</h3>
          <p>${esc((b.agents || []).join(", "))}</p>
          <p class="meta">${esc((b.period || {}).since ? `${fmtTime(b.period.since)} → ${fmtTime(b.period.until)}` : "")}${b.model ? ` · ${esc(b.model)}` : ""} · ${b.feedback} feedback item${b.feedback === 1 ? "" : "s"}</p>
        </a>`).join("")
      : `<div class="empty">No briefings yet. Let agents report, then generate a briefing over the last 7 or 30 days.</div>`;
    setHTML($("briefingList"), html, `briefings:${briefings.map((b) => `${b.id}:${b.status}:${b.feedback}`).join(",")}`);
  }

  function renderFacts(facts) {
    const agents = (facts && facts.agents) || {};
    const ids = Object.keys(agents);
    if (!ids.length) return `<p class="empty">No agents were in this briefing.</p>`;
    let html = "";
    for (const id of ids) {
      const a = agents[id];
      const metrics = Object.entries(a.metrics || {}).map(([name, m]) => {
        const parts = [m.unit ? `${esc(String(m.latest))} ${esc(m.unit)}` : esc(String(m.latest))];
        if (m.assessment) parts.push(esc(m.assessment));
        return `<div class="metric"><b>${parts.join(" ")}</b><span>${esc(name)} · n=${esc(String(m.n))} · mean ${esc(String(Math.round(m.mean * 1000) / 1000))}</span></div>`;
      }).join("");
      const errors = (a.errors || []).map((e) => `<div class="finding"><b>${esc(e.code)} ×${esc(String(e.count))}</b><p>${esc(e.last_message || "")}</p></div>`).join("");
      html += `<section class="panel">
        <div class="sec-head"><h3><a href="#/agents/${esc(id)}">${esc(a.name || id)}</a></h3>${statusBadge(a.stale ? "stale" : (a.reports ? "reporting" : "never"))}</div>
        <p class="item-meta">${a.reports} report${a.reports === 1 ? "" : "s"} · last ${esc(fmtTime(a.last_report_at))}</p>
        ${metrics ? `<div class="metric-grid">${metrics}</div>` : ""}
        ${errors}
        ${Object.keys(a.feedback_followups || {}).length ? `<p class="item-meta">Feedback referenced by later reports: ${Object.entries(a.feedback_followups).map(([k, v]) => `${esc(k)} ×${esc(String(v))}`).join(", ")}</p>` : ""}
      </section>`;
    }
    const cross = facts.cross_agent || {};
    html += `<p class="panel-note">Across agents: ${cross.total_reports || 0} report(s); stale: ${(cross.stale_agents || []).map(esc).join(", ") || "none"}${Object.keys(cross.shared_errors || {}).length ? `; shared errors: ${Object.keys(cross.shared_errors).map(esc).join(", ")}` : ""}.</p>`;
    return html;
  }

  function renderBriefing(data) {
    setText($("briefingTitle"), fmtTime(data.generated_at));
    setText($("briefingMeta"), data.period && data.period.since ? `${fmtTime(data.period.since)} → ${fmtTime(data.period.until)} · ${(data.agents || []).join(", ")}` : (data.agents || []).join(", "));
    const syn = data.synthesis || {};
    const st = $("briefingStatus");
    if (st) {
      st.className = `badge badge--${statusTone(syn.status)}`;
      setText(st, String(syn.status || "unknown").replace(/_/g, " "));
    }
    let html = `<section class="panel"><div class="sec-head"><h3>Curator synthesis</h3></div>${synthesisHTML(syn, data.evidence || {})}</section>`;
    const feedback = data.feedback || [];
    html += `<section class="panel"><div class="sec-head"><h3>Feedback</h3><span class="sec-meta">${feedback.length} item${feedback.length === 1 ? "" : "s"}</span></div>${
      feedback.length ? feedback.map((f) => `<article class="feedback-card">
        <b>${esc(f.id)}</b> <a class="pill" href="#/agents/${esc(f.agent)}">${esc(f.agent)}</a>${f.confidence ? ` <span class="pill">${esc(f.confidence)}</span>` : ""}
        <p>${esc(f.text)}</p>
        ${evidenceHTML(data.evidence || {}, f.evidence)}
      </article>`).join("") : `<div class="empty">No feedback was kept in this briefing.</div>`
    }</section>`;
    html += `<section class="panel"><div class="sec-head"><h3>Computed facts</h3></div>${renderFacts(data.facts || {})}</section>`;
    setHTML($("briefingDetail"), html, `briefing:${data.id}:${syn.status}:${feedback.length}`);
  }

  async function loadBriefing(briefingId) {
    if (!briefingId) return;
    const data = await api(`/api/briefings/${encodeURIComponent(briefingId)}`);
    S.briefingData = data;
    renderBriefing(data);
    let evaluations = [];
    try {
      const result = await api(`/api/evaluations?target_type=briefing&target_id=${encodeURIComponent(data.id)}`);
      evaluations = result.evaluations || [];
    } catch {
      evaluations = [];
    }
    S.briefingEvaluations = evaluations;
    renderBriefingEvaluations(data, evaluations);
  }

  /* ---------- evaluations ---------- */

  function targetLabel(target) {
    const t = target || {};
    if (t.type === "briefing") return `Briefing ${t.id || ""}`;
    if (t.type === "case_report") return `Field report ${t.report_id || ""} (${t.case_id || ""})`;
    return "Unknown target";
  }

  function evalScoresHTML(scores) {
    const names = [["groundedness", "Groundedness"], ["evidence_coverage", "Evidence coverage"],
      ["calibration", "Calibration"], ["usefulness", "Usefulness"]];
    return `<div class="metric-grid">${names.map(([key, label]) =>
      `<div class="metric"><b>${esc(String((scores || {})[key] ?? "—"))} / 5</b><span>${label}</span></div>`).join("")}</div>`;
  }

  function evaluationBodyHTML(ev, evidence) {
    const det = ev.deterministic || {};
    const review = ev.model_review;
    const evaluator = ev.evaluator;
    let html = `<div class="report-status">${statusBadge(ev.status)}<span class="pill">${esc(ev.id)}</span><span class="item-meta">${esc(fmtTime(ev.created_at))}</span></div>`;
    if (ev.reason) html += `<p class="notice warn"><b>Reason:</b> ${esc(ev.reason)}</p>`;
    if (evaluator) {
      html += `<p><b>Evaluator:</b> ${esc(evaluator.name || evaluator.model_id || "")} <code>${esc(evaluator.model_id || "")}</code> · ${esc(evaluator.provider || "managed")}</p>`;
      if (evaluator.same_as_target_model) {
        html += `<p class="notice warn"><b>Self-review caveat:</b> this evaluator is the same model that wrote the target. Treat the review as a self-check, not an independent judge.</p>`;
      }
    } else {
      html += `<p class="item-meta">No evaluator model was selected or available; only deterministic metrics are recorded.</p>`;
    }
    const usage = det.usage || {};
    const kept = det.kept_blocks || {};
    const dropped = det.dropped_by_code || {};
    html += `<section class="eval-section"><h4>Deterministic metrics</h4>
      <div class="metric-grid">
        <div class="metric"><b>${esc(String(det.artifact_status ?? "unknown"))}</b><span>artifact status</span></div>
        <div class="metric"><b>${esc(String(det.attempts ?? 0))}</b><span>synthesis attempts</span></div>
        <div class="metric"><b>${esc(String(det.latency_s ?? 0))}s</b><span>synthesis latency</span></div>
        <div class="metric"><b>${esc(String(usage.prompt_tokens ?? 0))}</b><span>prompt tokens</span></div>
        <div class="metric"><b>${esc(String(usage.completion_tokens ?? 0))}</b><span>completion tokens</span></div>
      </div>
      <p class="item-meta">Kept blocks: ${Object.entries(kept).map(([k, v]) => `${esc(k)} ${esc(String(v))}`).join(" · ") || "none"}.</p>
      <p class="item-meta">Dropped by code: ${Object.entries(dropped).length ? Object.entries(dropped).map(([k, v]) => `${esc(k)} ${esc(String(v))}`).join(" · ") : "none"}.</p>
    </section>`;
    if (review) {
      html += `<section class="eval-section"><h4>Model review</h4>${evalScoresHTML(review.scores)}`;
      const safety = review.safety;
      html += `<p class="item-meta"><b>Safety:</b> ${safety ? statusBadge(safety.status) : `<span class="pill">not recorded</span>`}</p>`;
      if (safety && safety.note) html += `<p>${esc(safety.note.text)}</p>${evidenceHTML(evidence, safety.note.evidence)}`;
      if (review.summary) html += `<div class="report-block"><h4>Summary</h4><p>${esc(review.summary.text)}</p>${evidenceHTML(evidence, review.summary.evidence)}</div>`;
      const issues = review.issues || [];
      html += `<div class="report-block"><h4>Issues (${issues.length})</h4>${issues.length ? issues.map((it) =>
        `<div class="finding"><b>${esc(it.severity || "")} · ${esc(it.category || "")}</b><p>${esc(it.text || "")}</p>${evidenceHTML(evidence, it.evidence)}</div>`).join("") : `<p class="item-meta">No issues were kept.</p>`}</div>`;
      const strengths = review.strengths || [];
      html += `<div class="report-block"><h4>Strengths (${strengths.length})</h4>${strengths.length ? strengths.map((st) =>
        `<div class="finding"><p>${esc(st.text || "")}</p>${evidenceHTML(evidence, st.evidence)}</div>`).join("") : `<p class="item-meta">No strengths were kept.</p>`}</div></section>`;
    } else {
      html += `<p class="empty">No model review was kept. Only the deterministic metrics above are recorded.</p>`;
    }
    return html;
  }

  function evaluationCardHTML(ev, evidence) {
    return `<article class="result-run eval-card"><header><h4>${esc(targetLabel(ev.target))}</h4>${statusBadge(ev.status)}<span class="item-meta">${esc(ev.id)}</span></header>${evaluationBodyHTML(ev, evidence)}</article>`;
  }

  function evaluationsPanelHTML(opts) {
    const { targetType, targetId, caseId, reportId, evaluations, evidence, canRun } = opts;
    let html = "";
    if (canRun) {
      html += `<div class="row-actions"><button class="btn btn-primary btn-sm" type="button" data-action="run-evaluation" data-target-type="${esc(targetType)}" data-target-id="${esc(targetId || "")}" data-case-id="${esc(caseId || "")}" data-report-id="${esc(reportId || "")}">Run evaluation</button></div>`;
    }
    html += (evaluations || []).length
      ? evaluations.map((ev) => evaluationCardHTML(ev, evidence)).join("")
      : `<p class="empty">No evaluations yet.</p>`;
    return html;
  }

  function renderCaseEvaluations(data, report, evaluations) {
    const host = $("caseEvaluations");
    const meta = $("caseEvaluationMeta");
    if (!host) return;
    if (!report) {
      if (meta) setText(meta, "");
      setHTML(host, `<p class="empty">No field report yet. Run the analysis, then evaluate the stored report.</p>`, `caseeval:${data.id}:none`);
      return;
    }
    const reportId = report.id;
    const list = evaluations || [];
    if (meta) setText(meta, `${list.length} evaluation${list.length === 1 ? "" : "s"}`);
    setHTML(host, evaluationsPanelHTML({ targetType: "case_report", targetId: reportId, caseId: data.id,
      reportId, evaluations: list, evidence: report.evidence || {}, canRun: true }),
      `caseeval:${data.id}:${reportId}:${list.map((e) => `${e.id}:${e.status}`).join(",")}`);
  }

  function renderBriefingEvaluations(data, evaluations) {
    const host = $("briefingEvaluations");
    const meta = $("briefingEvaluationMeta");
    if (!host) return;
    const list = evaluations || [];
    if (meta) setText(meta, `${list.length} evaluation${list.length === 1 ? "" : "s"}`);
    setHTML(host, evaluationsPanelHTML({ targetType: "briefing", targetId: data.id, evaluations: list,
      evidence: data.evidence || {}, canRun: true }),
      `briefeval:${data.id}:${list.map((e) => `${e.id}:${e.status}`).join(",")}`);
  }

  async function loadEvaluations() {
    const data = await api("/api/evaluations");
    const list = data.evaluations || [];
    const html = list.length
      ? list.map((ev) => `<a class="list-card" href="#/evaluations/${esc(ev.id)}">
          <div class="card-top"><span class="pill">${esc(ev.id)}</span>${statusBadge(ev.status)}</div>
          <h3>${esc(targetLabel(ev.target))}</h3>
          <p>${ev.evaluator ? `Evaluator: ${esc(ev.evaluator.name || ev.evaluator.model_id || "")}${ev.evaluator.same_as_target_model ? " · self-review (same model as target)" : ""}` : "Deterministic metrics only"}</p>
          <p class="meta">${esc(fmtTime(ev.created_at))}${ev.reason ? ` · ${esc(ev.reason)}` : ""}</p>
        </a>`).join("")
      : `<div class="empty">No evaluations yet. Open a briefing or a case field report and run an evaluation.</div>`;
    setHTML($("evaluationList"), html, `evals:${list.map((e) => `${e.id}:${e.status}`).join(",")}`);
  }

  async function loadEvaluation(evaluationId) {
    const ev = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    S.evaluationId = evaluationId;
    S.evaluationData = ev;
    setText($("evaluationTitle"), targetLabel(ev.target));
    setText($("evaluationMeta"), `${ev.id} · ${fmtTime(ev.created_at)}${ev.evaluator ? ` · ${ev.evaluator.name || ev.evaluator.model_id}` : ""}`);
    const st = $("evaluationStatus");
    if (st) {
      st.className = `badge badge--${statusTone(ev.status)}`;
      setText(st, String(ev.status || "unknown").replace(/-/g, " "));
    }
    setHTML($("evaluationDetail"), `<section class="panel">${evaluationBodyHTML(ev, {})}</section>`,
      `eval:${ev.id}:${ev.status}`);
  }

  /* ---------- workspace navigation ---------- */

  async function openCasesView() {
    showWorkspace("cases");
    try { await loadCases(); } catch (err) { toast(err.message || "Could not load cases."); }
  }

  async function openCaseView(id) {
    S.caseId = id;
    S.caseData = null;
    showWorkspace("case");
    try { await refreshCaseData(); } catch (err) { toast(err.message || "Case not found"); location.hash = "#/cases"; }
  }

  async function openAgentsView() {
    showWorkspace("agents");
    try { await loadAgentsData(); } catch (err) { toast(err.message || "Could not load agents"); }
  }

  async function openAgentView(id) {
    S.agentId = id;
    showWorkspace("agent");
    try { await loadAgentData(); } catch (err) { toast(err.message || "Agent not found"); location.hash = "#/agents"; }
  }

  async function openBriefingsView() {
    showWorkspace("briefings");
    try { await loadBriefings(); } catch (err) { toast(err.message || "Could not load briefings"); }
  }

  async function openBriefingView(id) {
    S.briefingId = id;
    showWorkspace("briefing");
    try { await loadBriefing(id); } catch (err) { toast(err.message || "Briefing not found"); location.hash = "#/briefings"; }
  }

  async function openEvaluationsView() {
    showWorkspace("evaluations");
    try { await loadEvaluations(); } catch (err) { toast(err.message || "Could not load evaluations"); }
  }

  async function openEvaluationView(id) {
    S.evaluationId = id;
    S.evaluationData = null;
    showWorkspace("evaluation");
    try { await loadEvaluation(id); } catch (err) { toast(err.message || "Evaluation not found"); location.hash = "#/evaluations"; }
  }

  async function refreshWorkspace() {
    try {
      const slot = await api("/api/scheduler");
      S.slot = slot;
      renderSlot(slot);
    } catch {
      renderSlot(null);
    }
    try {
      if (S.view === "cases") await loadCases();
      else if (S.view === "case") await refreshCaseData();
      else if (S.view === "agents") await loadAgentsData();
      else if (S.view === "agent") await loadAgentData();
      else if (S.view === "briefings") await loadBriefings();
      else if (S.view === "briefing") await loadBriefing(S.briefingId);
      else if (S.view === "evaluations") await loadEvaluations();
      else if (S.view === "evaluation") await loadEvaluation(S.evaluationId);
    } catch {
      /* keep the last rendered view; a transient poll failure is not fatal */
    }
  }

  /* ---------- workspace forms and actions ---------- */

  async function submitNewCase() {
    const form = $("newCaseForm");
    const fd = new FormData(form);
    const payload = {};
    for (const key of ["title", "grower", "site", "crop", "notes"]) {
      const value = String(fd.get(key) || "").trim();
      if (value) payload[key] = value;
    }
    for (const key of ["lat", "lon"]) {
      const value = String(fd.get(key) || "").trim();
      if (value !== "") {
        const n = Number(value);
        if (!Number.isFinite(n)) throw new Error(`${key} must be a number`);
        payload[key] = n;
      }
    }
    if (!payload.title) throw new Error("a title is required");
    const created = await api("/api/cases", { method: "POST", body: JSON.stringify(payload) });
    form.reset();
    form.hidden = true;
    location.hash = `#/cases/${created.id}`;
    toast("Case created. Add the first data point.");
  }

  async function submitItem() {
    const button = $("itemForm").querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      const payload = await collectItemPayload();
      await api(`/api/cases/${encodeURIComponent(S.caseId)}/items`, { method: "POST", body: JSON.stringify(payload) });
      $("itemForm").reset();
      renderItemKindFields();
      toast("Data point added.");
      await refreshCaseData();
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function submitBriefing() {
    const value = ($("briefingPeriod") || {}).value || "7";
    const payload = {};
    if (value === "all") {
      payload.since = "1970-01-01T00:00:00Z";
    } else {
      const days = Number(value);
      payload.since = new Date(Date.now() - days * 24 * 3600 * 1000).toISOString();
    }
    const result = await api("/api/briefings", { method: "POST", body: JSON.stringify(payload) });
    toast(result.job_id ? "Briefing queued. It will appear here when the model slot is free." : "Briefing ready.");
    await refreshWorkspace();
  }

  /* ---------- polling ---------- */

  async function refresh() {
    let data;
    try {
      data = await api("/api/capabilities");
      $("offline").hidden = true;
    } catch {
      $("offline").hidden = false;
      return;
    }
    const caps = (data.capabilities || []).map((cap) => ({
      ...cap,
      ui_url: readerUrl(cap.ui_url),
    }));
    S.caps = caps;
    const ids = caps.map((c) => c.id).join(",");
    if (ids !== S.cardIds) {
      S.cardIds = ids;
      renderCards();
      renderRailList();
    } else {
      caps.forEach(updateCard);
    }

    if (S.readerSrc && !caps.some((c) => c.active && c.ui_url === S.readerSrc)) {
      S.readerSrc = null;
      $("readerFrame").src = "about:blank";
      $("readerLoading").hidden = true;
    }

    updateStats();
    updateRail();

    if (S.view === "reader") {
      const cap = capById(S.readerId);
      if (!cap || !cap.active) {
        const name = cap ? cap.name : "The reader";
        showShelf(true);
        toast(`${name} stopped.`);
      } else {
        updateTopbar();
      }
    } else {
      updateTopbar();
    }

    if (S.dialogId) {
      const cap = capById(S.dialogId);
      if (!cap) closeDialog();
      else {
        const jobId = (cap.install || {}).job_id;
        if (jobId) {
          const job = await fetchJob(jobId);
          if (S.dialogId === cap.id && job) S.dialogJob = job;
        } else {
          S.dialogJob = null;
        }
        updateDialog();
      }
    }
    await refreshWorkspace();
    autoActivate();
  }

  /* ---------- boot ---------- */

  function bindEvents() {
    document.addEventListener("click", (e) => {
      const el = e.target.closest("[data-action]");
      if (!el) return;
      if (el.tagName === "A") e.preventDefault();
      onAction(el.dataset.action, el.dataset.id || null, el);
    });

    const dialog = $("packDialog");
    $("packClose").addEventListener("click", closeDialog);
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) closeDialog();
    });
    dialog.addEventListener("close", () => {
      S.dialogId = null;
      S.dialogJob = null;
    });

    $("readerFrame").addEventListener("load", () => {
      $("readerLoading").hidden = true;
    });

    const newCaseForm = $("newCaseForm");
    if (newCaseForm) {
      newCaseForm.addEventListener("submit", (e) => {
        e.preventDefault();
        submitNewCase().catch((err) => toast(err.message || "Could not create the case."));
      });
    }
    const itemKind = $("itemKind");
    if (itemKind) itemKind.addEventListener("change", renderItemKindFields);
    renderItemKindFields();
    const itemForm = $("itemForm");
    if (itemForm) {
      itemForm.addEventListener("submit", (e) => {
        e.preventDefault();
        submitItem().catch((err) => toast(err.message || "Could not add the data point."));
      });
    }
    const briefingForm = $("briefingForm");
    if (briefingForm) {
      briefingForm.addEventListener("submit", (e) => {
        e.preventDefault();
        submitBriefing().catch((err) => toast(err.message || "Could not queue the briefing."));
      });
    }
    const slotCancel = $("slotCancel");
    if (slotCancel) slotCancel.addEventListener("click", () => onAction("cancel-model-job", null));

    window.addEventListener("hashchange", route);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refresh();
    });
  }

  async function boot() {
    bindEvents();
    await refresh();
    route();
    setInterval(() => {
      if (!document.hidden) refresh();
    }, 2000);
  }

  boot();
})();
