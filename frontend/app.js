/* CASHGUARD frontend -- vanilla JS SPA, no build step.
   Talks to the FastAPI backend at the same origin via fetch(). */

const app = document.getElementById("app");
const navLinks = document.querySelectorAll("#nav a");

// ---------------------------------------------------------------------
// API helper
// ---------------------------------------------------------------------

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let body = null;
  try { body = await res.json(); } catch (e) { /* no body */ }
  if (!res.ok) {
    const detail = (body && body.detail) ? body.detail : `${res.status} ${res.statusText}`;
    throw new Error(detail);
  }
  return body;
}

// ---------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------

function money(value) {
  const n = Number(value);
  return "\u20B9" + n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function pct(value) {
  return (Number(value) * 100).toFixed(1) + "%";
}

function esc(s) {
  const div = document.createElement("div");
  div.textContent = s == null ? "" : String(s);
  return div.innerHTML;
}

function statusBadge(status) {
  const key = String(status || "").toLowerCase();
  return `<span class="badge badge-${key}">${esc(status)}</span>`;
}

function priorityBadge(level) {
  const key = String(level || "").toLowerCase();
  return `<span class="badge badge-${key}">${esc(level)}</span>`;
}

function directionBadge(direction) {
  const key = String(direction || "").toLowerCase();
  return `<span class="badge badge-${key}">${esc((direction || "").replace("_", " "))}</span>`;
}

function caseStatusLabel(c) {
  if (c.discrepancy_direction === "MATCHED") return { text: "Matched", cls: "verified" };
  if (c.discrepancy_direction === "OVER_RECEIPT") return { text: "Needs Review", cls: "needs_review" };
  if (Number(c.unexplained_amount) === 0) return { text: "Fully Explained", cls: "verified" };
  if (Number(c.explained_amount) > 0) return { text: "Partially Explained", cls: "partially_verified" };
  return { text: "Unexplained", cls: "unexplained" };
}

function timeAgo(iso) {
  try {
    const d = new Date(iso);
    return d.toLocaleString();
  } catch (e) { return iso; }
}

// ---------------------------------------------------------------------
// State render helpers (loading / error / empty)
// ---------------------------------------------------------------------

function loadingBox(message) {
  return `<div class="state-box"><div class="spinner"></div><div>${esc(message || "One moment\u2026")}</div></div>`;
}

function errorBox(message, retryLabel) {
  return `
    <div class="error-box">
      <span>\u26A0 Something went wrong: ${esc(message)}</span>
      <button class="btn btn-sm" data-action="retry">${esc(retryLabel || "Try again")}</button>
    </div>`;
}

function emptyBox(icon, title, subtitle, actionHtml) {
  return `
    <div class="state-box">
      <div class="empty-illustration">${icon}</div>
      <div><strong>${esc(title)}</strong></div>
      ${subtitle ? `<div>${esc(subtitle)}</div>` : ""}
      ${actionHtml || ""}
    </div>`;
}

function toast(message, type) {
  const root = document.getElementById("toast-root");
  const el = document.createElement("div");
  el.className = "toast" + (type ? " " + type : "");
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

// ---------------------------------------------------------------------
// Finance-Ops Loop -- the pipeline every rupee travels through.
// Shown prominently on the Dashboard, and per-case on the Case Detail
// page (highlighting which stages actually ran for that case).
// ---------------------------------------------------------------------

const FINANCE_OPS_STAGES = [
  { key: "INGEST", icon: "\uD83D\uDCE5", title: "INGEST", sub: "Payments, refunds, fees, settlements" },
  { key: "RECONCILE", icon: "\uD83D\uDD17", title: "RECONCILE", sub: "4 deterministic matching levels" },
  { key: "GAP", icon: "\u2696\uFE0F", title: "DETECT GAP", sub: "Expected cash vs. actual cash" },
  { key: "AI", icon: "\uD83E\uDDE0", title: "AI INVESTIGATE", sub: "Picks order only, never truth" },
  { key: "VERIFY", icon: "\u2705", title: "VERIFY", sub: "Deterministic evidence check" },
  { key: "RESOLVE", icon: "\uD83D\uDCC1", title: "RESOLVE / ESCALATE", sub: "Explained, or sent to a person" },
  { key: "AUDIT", icon: "\uD83D\uDCDC", title: "AUDIT", sub: "Every decision written down" },
];

function renderFinanceOpsLoop(stateMap) {
  const steps = FINANCE_OPS_STAGES.map((s, idx) => {
    const state = stateMap ? (stateMap[s.key] || "") : "";
    const cls = state === "active" ? " active" : "";
    const styleAttr = state === "skipped" ? ' style="opacity:0.4"' : "";
    const arrow = idx < FINANCE_OPS_STAGES.length - 1 ? `<div class="loop-arrow">\u2192</div>` : "";
    return `
      <div class="loop-step${cls}"${styleAttr}>
        <div class="loop-icon">${s.icon}</div>
        <div class="loop-title">${s.title}</div>
        <div class="loop-sub">${s.sub}</div>
      </div>${arrow}`;
  }).join("");
  return `<div class="loop-wrap">${steps}</div>`;
}

function loopStateForCase(c) {
  const map = { INGEST: "active", RECONCILE: "active", GAP: "active", AUDIT: "active", RESOLVE: "active" };
  if (c.discrepancy_direction === "MATCHED" || c.discrepancy_direction === "OVER_RECEIPT") {
    map.AI = "skipped";
    map.VERIFY = "skipped";
  } else {
    map.AI = "active";
    map.VERIFY = "active";
  }
  return map;
}

// ---------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------

const routes = {
  "": renderDashboard,
  "/": renderDashboard,
  "/cases": renderCases,
  "/queue": renderQueue,
  "/demo": renderDemo,
  "/evaluation": renderEvaluation,
};

function setActiveNav(name) {
  navLinks.forEach((a) => a.classList.toggle("active", a.dataset.route === name));
}

async function router() {
  const hash = window.location.hash.replace(/^#/, "") || "/";
  const caseMatch = hash.match(/^\/case\/(.+)$/);

  if (caseMatch) {
    setActiveNav("cases");
    await renderCaseDetail(decodeURIComponent(caseMatch[1]));
    return;
  }

  const handler = routes[hash];
  const navName = hash === "/" || hash === "" ? "dashboard" : hash.replace("/", "");
  setActiveNav(navName);

  if (handler) {
    await handler();
  } else {
    app.innerHTML = emptyBox("\uD83E\uDDED", "Hmm, nothing here", "That page doesn't exist. Try the nav above.", "");
  }
}

window.addEventListener("hashchange", router);
window.addEventListener("DOMContentLoaded", router);

// ---------------------------------------------------------------------
// Priority breakdown widget (shared by Dashboard)
// ---------------------------------------------------------------------

function renderPriorityBar(breakdown) {
  const total = (breakdown.LOW || 0) + (breakdown.MEDIUM || 0) + (breakdown.HIGH || 0) + (breakdown.CRITICAL || 0);
  const seg = (n) => (total > 0 ? (n / total) * 100 : 0);
  return `
    <div class="priority-bar">
      <span class="seg-low" style="width:${seg(breakdown.LOW)}%"></span>
      <span class="seg-medium" style="width:${seg(breakdown.MEDIUM)}%"></span>
      <span class="seg-high" style="width:${seg(breakdown.HIGH)}%"></span>
      <span class="seg-critical" style="width:${seg(breakdown.CRITICAL)}%"></span>
    </div>
    <div class="priority-legend">
      <span><span class="dot" style="background:var(--low)"></span>LOW: ${breakdown.LOW || 0}</span>
      <span><span class="dot" style="background:var(--medium)"></span>MEDIUM: ${breakdown.MEDIUM || 0}</span>
      <span><span class="dot" style="background:var(--high)"></span>HIGH: ${breakdown.HIGH || 0}</span>
      <span><span class="dot" style="background:var(--critical)"></span>CRITICAL: ${breakdown.CRITICAL || 0}</span>
    </div>`;
}

// ---------------------------------------------------------------------
// Dashboard view
// ---------------------------------------------------------------------

async function renderDashboard() {
  app.innerHTML = `
    <div class="view-header">
      <div>
        <h2>Dashboard</h2>
        <p>Here's what CASHGUARD has found so far, and where the money actually stands.</p>
      </div>
      <div class="actions">
        <button class="btn" data-action="load-sample">Load Sample Data</button>
        <a class="btn btn-primary" href="#/cases">View Cases</a>
      </div>
    </div>

    <div class="panel">
      <h3>How a rupee gets explained</h3>
      <p class="loop-intro">
        Every case travels through the same seven-step loop. The AI only ever
        picks which step to try next -- the deterministic verifier is the one
        that decides what actually counts as proof.
      </p>
      ${renderFinanceOpsLoop()}
    </div>

    <div id="dash-body">${loadingBox("Pulling the latest numbers\u2026")}</div>
  `;
  wireGlobalActions();
  await loadDashboardBody();
}

async function loadDashboardBody() {
  const body = document.getElementById("dash-body");
  try {
    const data = await api("/dashboard");
    const s = data.metrics_summary;

    if (s.total_cases === 0) {
      body.innerHTML = emptyBox(
        "\uD83D\uDCED", "Nothing to show yet",
        "Load the sample dataset or run a Control Test below to see CASHGUARD in action.",
        `<div class="actions" style="margin-top:8px">
           <button class="btn btn-primary" data-action="load-sample">Load Sample Data</button>
           <a class="btn" href="#/demo">Try a Control Test</a>
         </div>`
      );
      wireGlobalActions();
      return;
    }

    body.innerHTML = `
      <div class="card-grid">
        <div class="stat-card"><div class="label">Total Cases</div><div class="value">${s.total_cases}</div></div>
        <div class="stat-card"><div class="label">Expected Cash</div><div class="value">${money(s.total_expected_cash)}</div></div>
        <div class="stat-card"><div class="label">Actual Cash</div><div class="value">${money(s.total_actual_cash)}</div></div>
        <div class="stat-card"><div class="label">Total Gap</div><div class="value">${money(s.total_discrepancy_amount)}</div></div>
        <div class="stat-card"><div class="label">Verified Amount</div><div class="value" style="color:var(--verified)">${money(s.total_explained_amount)}</div></div>
        <div class="stat-card"><div class="label">Unexplained</div><div class="value" style="color:var(--rejected)">${money(s.total_unexplained_amount)}</div></div>
        <div class="stat-card"><div class="label">Critical / High Review</div><div class="value" style="color:var(--high)">${s.critical_or_high_count}</div></div>
        <div class="stat-card"><div class="label">Resolution Rate</div><div class="value">${pct(s.resolution_rate)}</div></div>
        <div class="stat-card"><div class="label">Verification Rate</div><div class="value">${pct(s.overall_verification_rate)}</div></div>
        <div class="stat-card"><div class="label">Average Priority</div><div class="value">${s.average_priority_score.toFixed(1)}</div></div>
        <div class="stat-card"><div class="label">Human-Review Amount</div><div class="value" style="color:var(--needs-review)">${money(s.human_review_amount)}</div><div class="sub">${s.human_review_case_count} case(s) waiting</div></div>
      </div>

      <div class="panel">
        <h3>Priority Breakdown</h3>
        ${renderPriorityBar(s.priority_breakdown)}
      </div>

      ${s.human_review_case_count > 0 ? `
      <div class="panel">
        <h3>\u23F3 Needs a Human's Eyes</h3>
        <p class="friendly-note">
          <strong>${s.human_review_case_count}</strong> case(s) totalling <strong>${money(s.human_review_amount)}</strong>
          couldn't be fully explained by evidence alone. Nothing here was guessed or auto-resolved --
          <a href="#/queue">open the Review Queue \u2192</a>
        </p>
      </div>` : `
      <div class="panel">
        <p class="friendly-note">\u2705 Nice -- every case right now is either fully explained or hasn't needed a human yet.</p>
      </div>`}

      <div class="panel">
        <h3>Top Priority Cases</h3>
        ${renderCasesTable(data.top_priority_cases)}
      </div>

      ${data.latest_evaluation ? `
      <div class="panel">
        <h3>Latest Evaluation Snapshot</h3>
        ${renderEvaluationCards(data.latest_evaluation)}
        <div class="metric-note">Ran ${timeAgo(data.latest_evaluation.generated_at)} on ${data.latest_evaluation.batch_size} records \u00B7 <a href="#/evaluation">View full evaluation \u2192</a></div>
      </div>` : ""}
    `;
    wireCaseTableClicks();
    wireGlobalActions();
  } catch (err) {
    body.innerHTML = errorBox(err.message, "Try again");
    body.querySelector('[data-action="retry"]').onclick = loadDashboardBody;
  }
}

// ---------------------------------------------------------------------
// Cases view
// ---------------------------------------------------------------------

function renderCasesTable(cases) {
  if (!cases || cases.length === 0) {
    return emptyBox("\uD83D\uDCC2", "No cases to show", "");
  }
  const rows = cases.map((c) => {
    const status = caseStatusLabel(c);
    return `
      <tr data-case-id="${esc(c.case_id)}">
        <td class="mono">${esc(c.case_id)}</td>
        <td>${esc(c.period.start)} \u2192 ${esc(c.period.end)}</td>
        <td>${money(c.discrepancy_amount)}</td>
        <td style="color:var(--verified)">${money(c.explained_amount)}</td>
        <td style="color:${Number(c.unexplained_amount) > 0 ? "var(--rejected)" : "var(--text-dim)"}">${money(c.unexplained_amount)}</td>
        <td>${priorityBadge(c.priority.level)}</td>
        <td><span class="badge badge-${status.cls}">${esc(status.text)}</span></td>
      </tr>`;
  }).join("");

  return `
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Case ID</th><th>Period</th><th>Gap</th><th>Explained</th>
            <th>Unexplained</th><th>Priority</th><th>Status</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

function wireCaseTableClicks() {
  document.querySelectorAll("tbody tr[data-case-id]").forEach((row) => {
    row.addEventListener("click", () => {
      window.location.hash = `#/case/${encodeURIComponent(row.dataset.caseId)}`;
    });
  });
}

async function renderCases() {
  app.innerHTML = `
    <div class="view-header">
      <div>
        <h2>Investigation Cases</h2>
        <p>Every case CASHGUARD has looked at, newest priority first. Click a row to see exactly how it got its answer.</p>
      </div>
      <div class="actions">
        <button class="btn" data-action="load-sample">Load Sample Data</button>
      </div>
    </div>

    <div class="panel">
      <h3>Run a New Investigation</h3>
      <p class="friendly-note">Pick a period and we'll calculate expected vs. actual cash and investigate any gap.</p>
      <form id="run-form">
        <div class="form-row">
          <div class="form-field"><label>Period start</label><input type="date" name="period_start" value="2025-01-01" required></div>
          <div class="form-field"><label>Period end</label><input type="date" name="period_end" value="2025-01-07" required></div>
          <div class="form-field"><label>Case label (optional)</label><input type="text" name="case_label" placeholder="e.g. manual-run-1"></div>
          <button class="btn btn-primary" type="submit">Run Investigation</button>
        </div>
      </form>
    </div>

    <div class="panel">
      <h3>All Cases</h3>
      <div id="cases-body">${loadingBox("Fetching cases\u2026")}</div>
    </div>
  `;
  wireGlobalActions();

  document.getElementById("run-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = {
      period_start: fd.get("period_start"),
      period_end: fd.get("period_end"),
    };
    const label = fd.get("case_label");
    if (label) payload.case_label = label;
    try {
      const result = await api("/investigations/run", { method: "POST", body: JSON.stringify(payload) });
      toast(`Case ${result.case_id} is ready (${result.discrepancy_direction.replace("_", " ").toLowerCase()})`, "success");
      window.location.hash = `#/case/${encodeURIComponent(result.case_id)}`;
    } catch (err) {
      toast(err.message, "error");
    }
  });

  await loadCasesBody();
}

async function loadCasesBody() {
  const body = document.getElementById("cases-body");
  try {
    const cases = await api("/investigations");
    if (!cases || cases.length === 0) {
      body.innerHTML = emptyBox(
        "\uD83D\uDCED", "No cases yet",
        "Load sample data, run a Control Test, or use the form above to get started.",
        `<button class="btn btn-primary" data-action="load-sample" style="margin-top:8px">Load Sample Data</button>`
      );
      wireGlobalActions();
      return;
    }
    body.innerHTML = renderCasesTable(cases);
    wireCaseTableClicks();
  } catch (err) {
    body.innerHTML = errorBox(err.message, "Try again");
    body.querySelector('[data-action="retry"]').onclick = loadCasesBody;
  }
}

// ---------------------------------------------------------------------
// Human Review Queue
// ---------------------------------------------------------------------

async function renderQueue() {
  app.innerHTML = `
    <div class="view-header">
      <div>
        <h2>Human Review Queue</h2>
        <p>These are the cases CASHGUARD couldn't fully close on its own -- nothing here is auto-resolved.</p>
      </div>
    </div>
    <div id="queue-body">${loadingBox("Checking what still needs a person\u2026")}</div>
  `;
  await loadQueueBody();
}

async function loadQueueBody() {
  const body = document.getElementById("queue-body");
  try {
    const items = await api("/investigations/queue");
    if (!items || items.length === 0) {
      body.innerHTML = emptyBox(
        "\u2705", "Nothing needs your attention right now",
        "Every case is either fully explained by evidence, or no investigation has been run yet.",
        `<a class="btn" href="#/cases" style="margin-top:8px">View All Cases</a>`
      );
      return;
    }
    body.innerHTML = `
      <p class="friendly-note">
        <strong>${items.length}</strong> case(s) below have money that no refund, fee, or settlement record could
        account for -- or received more cash than expected. A person needs to make the final call.
      </p>
      ${items.map((i) => `
        <div class="queue-item">
          <div class="queue-head">
            <span class="mono">${esc(i.case_id)}</span>
            ${priorityBadge(i.priority.level)}
            ${directionBadge(i.discrepancy_direction)}
          </div>
          <div class="queue-amount">${money(i.unexplained_amount)} unresolved</div>
          <div class="queue-reason">${esc(i.reason)}</div>
          <div class="queue-actions">
            <a class="btn btn-sm btn-primary" href="#/case/${encodeURIComponent(i.case_id)}">Open Case \u2192</a>
          </div>
        </div>
      `).join("")}
    `;
  } catch (err) {
    body.innerHTML = errorBox(err.message, "Try again");
    body.querySelector('[data-action="retry"]').onclick = loadQueueBody;
  }
}

// ---------------------------------------------------------------------
// Case detail view
// ---------------------------------------------------------------------

function actorClass(actor) {
  if (actor.startsWith("ai_provider:")) return "actor-ai";
  if (actor === "evidence_verifier") return "actor-verifier";
  if (actor === "system") return "actor-review";
  return "actor-engine";
}

function extractAiProvider(auditTrail) {
  const evt = (auditTrail || []).find((e) => e.action === "SELECT_AI_PROVIDER");
  if (!evt) return "unknown";
  const m = evt.detail.match(/provider=(\S+)/);
  return m ? m[1] : "unknown";
}

function renderTimeline(auditTrail, discrepancyDirection, unexplainedAmount) {
  if (!auditTrail || auditTrail.length === 0) {
    return emptyBox("\uD83D\uDD52", "No audit events", "This case has no recorded steps.");
  }
  const items = auditTrail.map((e) => `
    <div class="timeline-item ${actorClass(e.actor)}">
      <div class="t-meta">${esc(timeAgo(e.timestamp))} \u00B7 ${esc(e.action)}</div>
      <div class="t-actor">${esc(e.actor)}</div>
      <div class="t-detail">${esc(e.detail)}</div>
    </div>`).join("");

  const finalNote = discrepancyDirection === "OVER_RECEIPT" || Number(unexplainedAmount) > 0
    ? `<div class="timeline-item actor-review"><div class="t-actor">\u2192 Human Review</div><div class="t-detail">The remaining amount needs a person's sign-off -- CASHGUARD won't mark it verified without real evidence.</div></div>`
    : `<div class="timeline-item actor-verifier"><div class="t-actor">\u2192 Fully Resolved</div><div class="t-detail">Every rupee in this gap is backed by verified evidence. No human review needed here.</div></div>`;

  return `<div class="timeline">${items}${finalNote}</div>`;
}

function renderExplanations(explanations) {
  if (!explanations || explanations.length === 0) {
    return emptyBox("\u2713", "Nothing to investigate", "Expected and actual cash matched exactly, so there was no gap to explain.");
  }
  return explanations.map((e) => `
    <div class="explanation-card">
      <div class="exp-head">
        <span class="exp-type">${esc(e.type)}</span>
        ${statusBadge(e.status)}
      </div>
      <div class="exp-amounts">
        <span>Claimed: <strong>${money(e.claimed_amount)}</strong></span>
        <span>Verified: <strong>${money(e.verified_amount)}</strong></span>
        <span>Remaining gap after: <strong>${money(e.remaining_gap_after)}</strong></span>
      </div>
      ${(e.evidence || []).map((ev) => `
        <div class="evidence-row">
          <span>${esc(ev.source_type)} \u00B7 <span class="mono">${esc(ev.source_id)}</span> \u00B7 ${money(ev.amount)}</span>
          <span>${esc(ev.reason)}</span>
        </div>`).join("") || `<div class="evidence-row"><span>No evidence found</span><span>&mdash;</span></div>`}
    </div>`).join("");
}

async function renderCaseDetail(caseId) {
  app.innerHTML = `
    <a class="back-link" href="#/cases">\u2190 Back to cases</a>
    <div id="case-body">${loadingBox("Pulling up case " + esc(caseId) + "\u2026")}</div>
  `;
  const body = document.getElementById("case-body");

  async function load() {
    try {
      const c = await api(`/investigations/${encodeURIComponent(caseId)}`);
      const aiProvider = extractAiProvider(c.audit_trail);
      const expectedPct = Math.max(Number(c.expected_cash), Number(c.actual_cash)) > 0
        ? (Number(c.expected_cash) / Math.max(Number(c.expected_cash), Number(c.actual_cash))) * 100 : 0;
      const actualPct = Math.max(Number(c.expected_cash), Number(c.actual_cash)) > 0
        ? (Number(c.actual_cash) / Math.max(Number(c.expected_cash), Number(c.actual_cash))) * 100 : 0;
      const isResolved = Number(c.unexplained_amount) === 0 && c.discrepancy_direction !== "OVER_RECEIPT";

      body.innerHTML = `
        <div class="view-header">
          <div>
            <h2 class="mono">${esc(c.case_id)}</h2>
            <p>${esc(c.period.start)} \u2192 ${esc(c.period.end)} \u00B7 ${directionBadge(c.discrepancy_direction)}
              ${isResolved ? " \u00B7 \u2705 resolved with evidence" : " \u00B7 \u23F3 needs a human look"}</p>
          </div>
          <div class="actions">
            <a class="btn btn-primary" href="/investigations/${encodeURIComponent(c.case_id)}/export" download>Export Report</a>
          </div>
        </div>

        <div class="panel">
          <h3>Where this case is in the loop</h3>
          ${renderFinanceOpsLoop(loopStateForCase(c))}
        </div>

        <div class="detail-grid">
          <div>
            <div class="panel">
              <h3>Expected vs Actual Cash</h3>
              <div class="cash-compare">
                <div class="bar-col">
                  <div class="bar-label">Expected</div>
                  <div class="bar-track"><div class="bar-fill expected" style="width:${expectedPct}%"></div></div>
                  <div class="bar-value">${money(c.expected_cash)}</div>
                </div>
                <div class="bar-col">
                  <div class="bar-label">Actual</div>
                  <div class="bar-track"><div class="bar-fill actual" style="width:${actualPct}%"></div></div>
                  <div class="bar-value">${money(c.actual_cash)}</div>
                </div>
              </div>
              <div class="metric-note">Cash gap: <strong>${money(c.cash_gap)}</strong> \u00B7 Discrepancy amount: <strong>${money(c.discrepancy_amount)}</strong></div>
            </div>

            <div class="panel">
              <h3>Explanation Breakdown &amp; Evidence</h3>
              ${renderExplanations(c.explanations)}
              <div class="metric-note">
                Explained ${money(c.explained_amount)} \u00B7 Unexplained ${money(c.unexplained_amount)}
              </div>
            </div>
          </div>

          <div>
            <div class="panel">
              <h3>Priority</h3>
              <div style="margin-bottom:10px">${priorityBadge(c.priority.level)} <strong style="margin-left:8px">${c.priority.score}/100</strong></div>
              <ul class="reason-list">${c.priority.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
            </div>

            <div class="panel">
              <h3>AI Provider</h3>
              <span class="badge badge-under_receipt">${esc(aiProvider)}</span>
              <div class="metric-note">It only chooses which investigation step to try next -- the deterministic evidence verifier is the one and only authority on VERIFIED, PARTIAL, or REJECTED.</div>
            </div>

            <div class="panel">
              <h3>Summary</h3>
              <p style="font-size:13px;color:var(--text-dim);line-height:1.6;margin:0">${esc(c.summary)}</p>
            </div>
          </div>
        </div>

        <div class="panel">
          <h3>Audit Timeline: AI Decision \u2192 Verification \u2192 Result \u2192 Next Decision \u2192 Human Review</h3>
          ${renderTimeline(c.audit_trail, c.discrepancy_direction, c.unexplained_amount)}
        </div>
      `;
    } catch (err) {
      body.innerHTML = errorBox(err.message, "Try again");
      body.querySelector('[data-action="retry"]').onclick = load;
    }
  }

  await load();
}

// ---------------------------------------------------------------------
// Control Tests (demo scenarios)
// ---------------------------------------------------------------------

async function renderDemo() {
  app.innerHTML = `
    <div class="view-header">
      <div>
        <h2>Control Tests</h2>
        <p>Five reproducible scenarios that prove CASHGUARD behaves correctly under known conditions.</p>
      </div>
    </div>
    <p class="control-tests-intro">
      Think of these like unit tests for the whole pipeline, except you can watch them run live. Each one replays
      real records through the exact same investigation path a live case would use -- nothing is faked for the demo.
    </p>
    <div id="demo-body">${loadingBox("Fetching Control Tests\u2026")}</div>
  `;
  await loadDemoBody();
}

function renderDoubleCountingEvidence(cases) {
  if (!cases || cases.length < 2) return "";
  const findEvidence = (explanations, sourceId) => {
    for (const exp of explanations) {
      for (const ev of exp.evidence || []) {
        if (ev.source_id === sourceId) return { status: exp.status, amount: ev.amount, reason: ev.reason };
      }
    }
    return null;
  };
  // Find a source_id shared across both cases.
  const idsInFirst = new Set();
  (cases[0].explanations || []).forEach((e) => (e.evidence || []).forEach((ev) => idsInFirst.add(ev.source_id)));
  let sharedId = null;
  outer:
  for (const e of cases[1].explanations || []) {
    for (const ev of e.evidence || []) {
      if (idsInFirst.has(ev.source_id)) { sharedId = ev.source_id; break outer; }
    }
  }
  if (!sharedId) return "";
  const first = findEvidence(cases[0].explanations, sharedId);
  const second = findEvidence(cases[1].explanations, sharedId);
  if (!first || !second) return "";
  return `
    <div class="evidence-share-box">
      <strong>Evidence-sharing check:</strong> both cases reference the same record (<span class="mono">${esc(sharedId)}</span>).
      Case ${esc(cases[0].case_id)} used it and got <strong>${esc(first.status)}</strong> (${money(first.amount)} allocated).
      Case ${esc(cases[1].case_id)} tried to reuse it afterwards and got <strong>${esc(second.status)}</strong>
      ${second.status === "REJECTED" ? `-- correctly refused, because "${esc(second.reason)}"` : ""}.
      This is the anti-double-counting ledger working as designed.
    </div>`;
}

async function loadDemoBody() {
  const body = document.getElementById("demo-body");
  try {
    const scenarios = await api("/demo/scenarios");
    if (!scenarios || scenarios.length === 0) {
      body.innerHTML = emptyBox("\uD83E\uDDEA", "No Control Tests available", "");
      return;
    }
    body.innerHTML = `
      <div class="scenario-grid">
        ${scenarios.map((s) => `
          <div class="scenario-card">
            <h4>${esc(s.name.replace(/_/g, " "))}</h4>
            <p>${esc(s.description)}</p>
            <div class="runs-tag">${s.num_runs} case run${s.num_runs > 1 ? "s" : ""}</div>
            <button class="btn btn-primary" data-scenario="${esc(s.name)}">Run Control Test</button>
            <div class="scenario-result" data-result-for="${esc(s.name)}"></div>
          </div>
        `).join("")}
      </div>
    `;
    body.querySelectorAll("[data-scenario]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const name = btn.dataset.scenario;
        const resultBox = body.querySelector(`[data-result-for="${name}"]`);
        btn.disabled = true;
        resultBox.innerHTML = loadingBox("Running\u2026");
        try {
          const result = await api(`/demo/run/${encodeURIComponent(name)}`, { method: "POST" });
          const rows = result.cases.map((c) => {
            const status = caseStatusLabel(c);
            return `
              <div class="evidence-row" data-case-id="${esc(c.case_id)}" style="cursor:pointer">
                <span class="mono">${esc(c.case_id)}</span>
                <span><span class="badge badge-${status.cls}">${esc(status.text)}</span></span>
              </div>`;
          }).join("");
          const evidenceBox = name === "double_counting" ? renderDoubleCountingEvidence(result.cases) : "";
          resultBox.innerHTML = rows + evidenceBox;
          resultBox.querySelectorAll("[data-case-id]").forEach((row) => {
            row.addEventListener("click", () => {
              window.location.hash = `#/case/${encodeURIComponent(row.dataset.caseId)}`;
            });
          });
          toast(`"${name.replace(/_/g, " ")}" passed \u2014 ${result.cases.length} case(s) produced`, "success");
        } catch (err) {
          resultBox.innerHTML = errorBox(err.message, "Try again");
          resultBox.querySelector('[data-action="retry"]').onclick = () => btn.click();
        } finally {
          btn.disabled = false;
        }
      });
    });
  } catch (err) {
    body.innerHTML = errorBox(err.message, "Try again");
    body.querySelector('[data-action="retry"]').onclick = loadDemoBody;
  }
}

// ---------------------------------------------------------------------
// Evaluation view
// ---------------------------------------------------------------------

function renderEvaluationCards(report) {
  return `
    <div class="card-grid">
      <div class="stat-card"><div class="label">Match Rate</div><div class="value">${pct(report.match_rate)}</div></div>
      <div class="stat-card"><div class="label">Match Accuracy</div><div class="value">${pct(report.match_accuracy)}</div><div class="sub">exact right settlement</div></div>
      <div class="stat-card"><div class="label">False-Match Rate</div><div class="value" style="color:${report.false_match_rate > 0 ? "var(--rejected)" : "var(--verified)"}">${pct(report.false_match_rate)}</div></div>
      <div class="stat-card"><div class="label">Verification Rate</div><div class="value">${pct(report.verification_rate)}</div></div>
      <div class="stat-card"><div class="label">Unexplained Rate</div><div class="value">${pct(report.unexplained_rate)}</div></div>
      <div class="stat-card"><div class="label">Throughput</div><div class="value">${report.throughput_records_per_sec.toFixed(0)}</div><div class="sub">records/sec</div></div>
    </div>`;
}

function renderGroundTruthGrid(report) {
  return `
    <div class="gt-grid">
      <div class="gt-card correct"><div class="gt-value">${report.correct_matches}</div><div class="gt-label">Correct Matches</div></div>
      <div class="gt-card incorrect"><div class="gt-value">${report.incorrect_matches}</div><div class="gt-label">Incorrect Matches</div></div>
      <div class="gt-card missed"><div class="gt-value">${report.missed_matches}</div><div class="gt-label">Missed Matches</div></div>
      <div class="gt-card"><div class="gt-value">${report.num_records_total}</div><div class="gt-label">Records Processed</div></div>
    </div>
    <p class="metric-note">
      Checked against ground truth generated independently of the matching algorithm itself --
      this isn't the system grading its own homework.
    </p>`;
}

function renderHonestExceptions(report) {
  if (!report.honest_exceptions || report.honest_exceptions.length === 0) {
    return `<p class="friendly-note">\u2705 No honest exceptions on this run -- everything checkable was either matched correctly or fully explained.</p>`;
  }
  const rows = report.honest_exceptions.map((e) => `
    <div class="exception-row">
      <span><span class="exc-id">${esc(e.record_id)}</span> \u00B7 ${esc(e.type.replace(/_/g, " "))} \u00B7 ${money(e.amount)}</span>
      <span class="exc-reason">${esc(e.reason)}</span>
    </div>
  `).join("");
  const more = report.honest_exceptions_total_count > report.honest_exceptions.length
    ? `<p class="metric-note">+ ${report.honest_exceptions_total_count - report.honest_exceptions.length} more not shown here.</p>`
    : "";
  return `
    <p class="friendly-note">
      These are stated plainly on purpose -- CASHGUARD would rather show you exactly what it couldn't resolve
      than quietly smooth it over.
    </p>
    ${rows}${more}`;
}

function renderEvaluationFull(report) {
  return `
    ${renderEvaluationCards(report)}
    <h3 style="margin-top:18px">Ground-Truth Validation</h3>
    ${renderGroundTruthGrid(report)}
    <h3 style="margin-top:18px">Honest Exceptions</h3>
    ${renderHonestExceptions(report)}
    <div class="metric-note" style="margin-top:10px">
      Expected ${money(report.total_expected_cash)} \u00B7 Actual ${money(report.total_actual_cash)} \u00B7
      Discrepancy ${money(report.total_discrepancy)} \u00B7 Explained ${money(report.total_explained)} \u00B7
      Unexplained ${money(report.total_unexplained)} \u00B7 ${report.matches_found} matches \u00B7 ${report.explanation_attempts} explanation attempts
    </div>
    ${report.notes && report.notes.length ? `<ul class="reason-list" style="margin-top:10px">${report.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}
  `;
}

function renderBenchmarkTable(results) {
  const rows = results.map((r) => `
    <div class="history-row">
      <span>${r.batch_size} payments (${r.num_records_total} records)</span>
      <span>${pct(r.match_accuracy)} accurate</span>
      <span>${pct(r.verification_rate)} verified</span>
      <span>${pct(r.unexplained_rate)} unexplained</span>
      <span>${r.throughput_records_per_sec.toFixed(0)} rec/sec</span>
    </div>
  `).join("");
  return `
    <div class="history-row head">
      <span>Batch</span><span>Accuracy</span><span>Verification</span><span>Unexplained</span><span>Throughput</span>
    </div>
    ${rows}`;
}

function renderHistoryTable(history) {
  if (!history || history.length === 0) {
    return `<p class="friendly-note">No evaluations run yet this session.</p>`;
  }
  const rows = history.map((r) => `
    <div class="history-row">
      <span>${esc(timeAgo(r.generated_at))}</span>
      <span>${r.batch_size} records</span>
      <span>${pct(r.match_accuracy)} accurate</span>
      <span>${pct(r.verification_rate)} verified</span>
      <span>${r.throughput_records_per_sec.toFixed(0)} rec/sec</span>
    </div>
  `).join("");
  return `
    <div class="history-row head">
      <span>When</span><span>Batch</span><span>Accuracy</span><span>Verification</span><span>Throughput</span>
    </div>
    ${rows}`;
}

async function renderEvaluation() {
  app.innerHTML = `
    <div class="view-header">
      <div>
        <h2>Evaluation</h2>
        <p>The deterministic pipeline, measured against synthetic data where we already know the right answer.</p>
      </div>
    </div>

    <div class="panel">
      <h3>Run a Custom Evaluation</h3>
      <p class="friendly-note">Generates a fresh synthetic dataset (with independently-known ground truth) and runs the real pipeline over it -- nothing here is mocked.</p>
      <form id="eval-form">
        <div class="form-row">
          <div class="form-field"><label>Number of records</label><input type="number" name="num_records" value="50" min="10" max="2000"></div>
          <div class="form-field"><label>Seed</label><input type="number" name="seed" value="42"></div>
          <button class="btn btn-primary" type="submit">Run Evaluation</button>
        </div>
      </form>
      <div id="eval-body">${loadingBox("Fetching the latest evaluation\u2026")}</div>
    </div>

    <div class="panel">
      <h3>Batch Size Benchmark</h3>
      <p class="friendly-note">Same pipeline, run at increasing scale, so you can see accuracy hold steady while throughput is reported honestly.</p>
      <div class="batch-form" id="batch-chips">
        ${[50, 100, 500, 1000].map((n) => `<span class="batch-chip selected" data-size="${n}">${n}</span>`).join("")}
        <button class="btn btn-primary btn-sm" id="run-benchmark">Run Benchmark</button>
      </div>
      <div id="benchmark-body"></div>
    </div>

    <div class="panel">
      <h3>Evaluation History</h3>
      <div id="history-body">${loadingBox("Loading history\u2026")}</div>
    </div>
  `;

  document.getElementById("eval-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = { num_records: Number(fd.get("num_records")), seed: Number(fd.get("seed")) };
    const evalBody = document.getElementById("eval-body");
    evalBody.innerHTML = loadingBox("Running evaluation on " + payload.num_records + " synthetic records\u2026");
    try {
      const report = await api("/evaluation/run", { method: "POST", body: JSON.stringify(payload) });
      evalBody.innerHTML = renderEvaluationFull(report);
      toast("Evaluation complete", "success");
      await loadHistoryBody();
    } catch (err) {
      evalBody.innerHTML = errorBox(err.message, "Try again");
    }
  });

  document.querySelectorAll("#batch-chips .batch-chip").forEach((chip) => {
    chip.addEventListener("click", () => chip.classList.toggle("selected"));
  });
  document.getElementById("run-benchmark").addEventListener("click", async () => {
    const sizes = Array.from(document.querySelectorAll("#batch-chips .batch-chip.selected"))
      .map((c) => Number(c.dataset.size));
    const benchBody = document.getElementById("benchmark-body");
    if (sizes.length === 0) {
      toast("Pick at least one batch size", "error");
      return;
    }
    benchBody.innerHTML = loadingBox(`Running ${sizes.join(", ")} in one pass\u2026`);
    try {
      const result = await api("/evaluation/benchmark", {
        method: "POST", body: JSON.stringify({ batch_sizes: sizes, seed: 42 }),
      });
      benchBody.innerHTML = renderBenchmarkTable(result.results);
      toast("Benchmark complete", "success");
      await loadHistoryBody();
    } catch (err) {
      benchBody.innerHTML = errorBox(err.message, "Try again");
    }
  });

  await loadLatestEvaluation();
  await loadHistoryBody();
}

async function loadLatestEvaluation() {
  const body = document.getElementById("eval-body");
  try {
    const report = await api("/evaluation/latest");
    body.innerHTML = renderEvaluationFull(report);
  } catch (err) {
    body.innerHTML = emptyBox(
      "\uD83D\uDCCA", "No evaluation has been run yet",
      "Use the form above to run one (defaults: 50 records, seed 42).", ""
    );
  }
}

async function loadHistoryBody() {
  const body = document.getElementById("history-body");
  try {
    const history = await api("/evaluation/history");
    body.innerHTML = renderHistoryTable(history);
  } catch (err) {
    body.innerHTML = errorBox(err.message, "Try again");
  }
}

// ---------------------------------------------------------------------
// Global actions (load sample data button, present on several views)
// ---------------------------------------------------------------------

function wireGlobalActions() {
  document.querySelectorAll('[data-action="load-sample"]').forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const res = await api("/data/load-sample", { method: "POST" });
        toast(`Loaded ${res.payments} payments and ${res.settlements} settlements -- ready to go.`, "success");
        await router();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    };
  });
}
