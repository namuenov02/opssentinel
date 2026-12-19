"use strict";

const view = document.querySelector("#view");
const nav = document.querySelector("#tabs");
const who = document.querySelector("#who");
const msg = document.querySelector("#msg");
let current = "proposals";

// ---------- helpers (everything goes through textContent, never innerHTML) ----------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function notify(text, isError = false) {
  msg.textContent = text;
  msg.className = isError ? "msg error" : "msg ok";
  msg.hidden = !text;
}

async function request(path, options) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

const postJson = (path, body) =>
  request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString() : "");

function fmtMinutes(minutes) {
  const total = Math.round(minutes);
  if (total < 60) return `${total} min`;
  return `${Math.floor(total / 60)} h ${String(total % 60).padStart(2, "0")}`;
}

const badge = (status) =>
  el("span", { class: "badge s-" + String(status).replace(/[^a-z_]/g, "") }, status);

const empty = (text) => el("p", { class: "empty" }, text);
const card = (...children) => el("article", { class: "card" }, children);
const chips = (items) => items.map((item) => el("span", { class: "chip" }, item));

// ---------- actions ----------

async function decide(id, kind) {
  const name = who.value.trim();
  if (!name) {
    notify("Enter your name first (top right).", true);
    who.focus();
    return;
  }
  try {
    const base = `/proposals/${encodeURIComponent(id)}`;
    if (kind === "approve") {
      await postJson(`${base}/approve`, { approved_by: name });
      notify("Proposal approved.");
    } else {
      const reason = window.prompt("Reason for rejecting (optional):");
      if (reason === null) return;
      await postJson(`${base}/reject`, { rejected_by: name, reason });
      notify("Proposal rejected.");
    }
  } catch (err) {
    notify(err.message, true);
  }
  await refresh();
}

async function run(id) {
  if (!window.confirm("Execute this approved action?")) return;
  try {
    const record = await postJson(`/proposals/${encodeURIComponent(id)}/execute`, {});
    notify(`Action ${record.status}.`, record.status === "failed");
  } catch (err) {
    notify(err.message, true);
  }
  await refresh();
}

// ---------- views ----------

function actionButtons(record) {
  const id = record.proposal.id;
  const buttons = [];
  if (record.status === "pending") {
    buttons.push(el("button", { class: "btn ok", onclick: () => decide(id, "approve") }, "Approve"));
    buttons.push(el("button", { class: "btn danger", onclick: () => decide(id, "reject") }, "Reject"));
  }
  if (record.status === "approved") {
    buttons.push(el("button", { class: "btn", onclick: () => run(id) }, "Execute"));
  }
  return buttons.length ? el("div", { class: "actions" }, buttons) : null;
}

function renderProposals(records) {
  if (!records.length) return empty("No proposals yet.");
  const order = { pending: 0, approved: 1 };
  const sorted = [...records].sort(
    (a, b) => (order[a.status] ?? 2) - (order[b.status] ?? 2),
  );
  return el("div", {}, sorted.map((record) => {
    const p = record.proposal;
    const result = record.result;
    return card(
      el("header", {}, el("h3", {}, `${p.action} → ${p.target}`), badge(record.status)),
      el("p", {}, p.justification),
      el("p", { class: "muted" }, `From ${p.source_type} ${p.source_id} · ${p.id}`),
      Object.keys(p.params).length
        ? el("p", { class: "muted" }, "params: " + JSON.stringify(p.params))
        : null,
      record.dry_run_command
        ? [el("p", { class: "muted" }, "Dry-run command"), el("pre", {}, record.dry_run_command.join(" "))]
        : null,
      record.guardrail_reasons.length
        ? el("ul", {}, record.guardrail_reasons.map((r) => el("li", {}, r)))
        : null,
      el("p", { class: "muted" }, "Evidence: ", chips(p.evidence_ids)),
      record.decided_by
        ? el("p", { class: "muted" },
            `Decided by ${record.decided_by} · ${fmtTime(record.decided_at)}` +
            (record.decision_reason ? ` · ${record.decision_reason}` : ""))
        : null,
      result
        ? [
            el("p", { class: "muted" },
              `Executed ${fmtTime(result.executed_at)} · ${result.success ? "success" : "failure"}`),
            result.output ? el("pre", {}, result.output) : null,
            result.recovery
              ? el("p", { class: "muted" },
                  `Recovery: ${result.recovery.recovered ? "recovered" : "not recovered"} ${result.recovery.detail}`)
              : null,
          ]
        : null,
      actionButtons(record),
    );
  }));
}

function reportBlock(id) {
  const pre = el("pre", {}, "Loading...");
  const details = el("details", {}, el("summary", {}, "Incident report"), pre);
  details.addEventListener("toggle", async () => {
    if (!details.open) return;
    pre.textContent = "Loading...";
    try {
      const res = await fetch(`/incidents/${encodeURIComponent(id)}/report`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      pre.textContent = await res.text();
    } catch (err) {
      pre.textContent = err.message;
    }
  });
  return details;
}

function renderIncidents(incidents) {
  if (!incidents.length) return empty("No incidents.");
  return el("div", {}, incidents.map((i) => {
    const fileName = "incident-" + i.id.replace(/[^A-Za-z0-9._-]/g, "_") + ".md";
    return card(
      el("header", {}, el("h3", {}, i.id), el("span", { class: "muted" }, fmtTime(i.detected_at))),
      el("p", {}, "Services affected: ", chips(i.services_affected)),
      el("p", { class: "muted" }, `${i.alerts_count} grouped alert(s)`),
      el("p", {}, "Probable causes"),
      el("ul", {}, i.probable_causes.map((c) =>
        el("li", {}, `${c.service} (${Math.round(c.score * 100)}%) — ${c.reason}`))),
      i.recent_changes.length
        ? [el("p", {}, "Recent changes"), el("ul", {}, i.recent_changes.map((c) => el("li", {}, c)))]
        : null,
      reportBlock(i.id),
      el("div", { class: "actions" },
        el("a", {
          class: "btn",
          href: `/incidents/${encodeURIComponent(i.id)}/report`,
          download: fileName,
        }, "Download .md")),
    );
  }));
}

function renderAlerts(alerts) {
  if (!alerts.length) return empty("No risk alerts.");
  return el("div", {}, alerts.map((a) => {
    const range = a.time_to_saturation_low !== null && a.time_to_saturation_high !== null
      ? ` (range ${fmtMinutes(a.time_to_saturation_low)} – ${fmtMinutes(a.time_to_saturation_high)})`
      : "";
    return card(
      el("header", {}, el("h3", {}, `${a.service} · ${a.resource}`), el("span", { class: "muted" }, fmtTime(a.created_at))),
      el("p", {}, `Saturation in about ${fmtMinutes(a.time_to_saturation_minutes)}${range}`),
      el("p", { class: "muted" }, `Current ${a.current_value} · threshold ${a.threshold} · ${a.id}`),
    );
  }));
}

function evidenceDetails(id) {
  const pre = el("pre", {}, "Loading...");
  const details = el("details", {}, el("summary", {}, id), pre);
  let loaded = false;
  details.addEventListener("toggle", async () => {
    if (!details.open || loaded) return;
    loaded = true;
    try {
      const ev = await request(`/evidence/${encodeURIComponent(id)}`);
      pre.textContent = JSON.stringify({ tool: ev.tool, params: ev.params, result: ev.result }, null, 2);
    } catch (err) {
      pre.textContent = err.message;
      loaded = false;
    }
  });
  return details;
}
function verificationNote(incidentId) {
  const note = el("p", { class: "muted" }, "Verification: loading...");
  request(`/diagnoses/${encodeURIComponent(incidentId)}/verification`)
    .then((v) => {
      note.textContent = `Verification: ${v.verified ? "passed" : "failed"}` +
        (v.rejected_claims.length ? ` · ${v.rejected_claims.length} claim(s) rejected` : "");
    })
    .catch(() => {
      note.textContent = "Verification: not recorded";
    });
  return note;
}
function renderDiagnoses(diagnoses) {
  if (!diagnoses.length) return empty("No diagnoses yet.");
  return el("div", {}, diagnoses.map((d) => card(
    el("header", {}, el("h3", {}, `${d.root_cause_service} (${d.incident_id})`), badge(d.confidence)),
    el("p", {}, d.root_cause_summary),
    verificationNote(d.incident_id),
    el("p", { class: "muted" }, "Claims and their evidence"),
    el("ul", {}, d.claims.map((c) =>
      el("li", {}, c.statement, c.evidence_ids.map(evidenceDetails)))),
  )));
}

function renderAudit(events) {
  if (!events.length) return empty("No events yet.");
  const rows = [...events].reverse().map((e) =>
    el("tr", {}, el("td", {}, fmtTime(e.at)), el("td", {}, e.event),
      el("td", {}, e.proposal_id), el("td", {}, e.actor ?? ""), el("td", {}, e.detail)));
  return el("table", {},
    el("thead", {}, el("tr", {}, ["Time", "Event", "Proposal", "Actor", "Detail"].map((h) => el("th", {}, h)))),
    el("tbody", {}, rows));
}

const tabs = {
  proposals: { label: "Proposals", load: () => request("/proposals"), render: renderProposals },
  incidents: { label: "Incidents", load: () => request("/incidents"), render: renderIncidents },
  alerts: { label: "Alerts", load: () => request("/alerts"), render: renderAlerts },
  diagnoses: { label: "Diagnoses", load: () => request("/diagnoses"), render: renderDiagnoses },
  audit: { label: "Audit", load: () => request("/audit"), render: renderAudit },
};

async function refresh(force = true) {
  // Do not collapse evidence panels the user is reading.
  if (!force && document.querySelector("details[open]")) return;
  try {
    const data = await tabs[current].load();
    view.replaceChildren(tabs[current].render(data));
  } catch (err) {
    notify(err.message, true);
  }
}

function buildTabs() {
  nav.replaceChildren(...Object.entries(tabs).map(([key, tab]) =>
    el("button", {
      "aria-current": String(key === current),
      onclick: () => {
        current = key;
        notify("");
        buildTabs();
        refresh();
      },
    }, tab.label)));
}

buildTabs();
refresh();
setInterval(() => refresh(false), 10000);