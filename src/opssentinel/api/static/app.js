"use strict";

// OpsSentinel web interface. No framework, no build step: everything is built with
// document.createElement and textContent (never innerHTML), under a strict CSP.

const view = document.querySelector("#view");
const nav = document.querySelector("#tabs");
const toastBox = document.querySelector("#toast");
const dialog = document.querySelector("#dialog");

const state = { me: null, info: null, tab: "overview", proposalFilter: "pending", counts: {} };

// ---------- helpers ----------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "style") Object.assign(node.style, value);  // CSSOM : autorisé par la CSP, contrairement à style="..."
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

let toastTimer = null;
function toast(text, isError = false) {
  toastBox.textContent = text;
  toastBox.className = isError ? "toast error" : "toast";
  toastBox.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastBox.hidden = true; }, isError ? 7000 : 3500);
}

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && state.me?.csrf_token) headers["X-CSRF-Token"] = state.me.csrf_token;
  const res = await fetch(path, {
    method, headers, credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) {
    window.location.assign("/login");
    throw new Error("Your session has ended.");
  }
  if (res.status === 204) return null;
  const isJson = (res.headers.get("content-type") || "").includes("json");
  const data = isJson ? await res.json().catch(() => ({})) : await res.text();
  if (!res.ok) {
    const detail = isJson ? data.detail : data;
    if (Array.isArray(detail)) throw new Error(detail.map((d) => d.msg || d).join("; "));
    throw new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
  }
  return data;
}

const can = (permission) => Boolean(state.me?.permissions.includes(permission));

function fmtTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  const seconds = (Date.now() - date.getTime()) / 1000;
  let ago = "";
  if (seconds < 60) ago = "just now";
  else if (seconds < 3600) ago = `${Math.floor(seconds / 60)} min ago`;
  else if (seconds < 86400) ago = `${Math.floor(seconds / 3600)} h ago`;
  else ago = `${Math.floor(seconds / 86400)} d ago`;
  return `${date.toLocaleString()} (${ago})`;
}

function fmtMinutes(minutes) {
  if (minutes === null || minutes === undefined) return "—";
  const total = Math.round(minutes);
  if (total < 60) return `${total} min`;
  return `${Math.floor(total / 60)} h ${String(total % 60).padStart(2, "0")}`;
}

function fmtValue(value, resource) {
  if (typeof value !== "number") return String(value);
  if ((resource === "memory" || resource === "disk") && value >= 1024 ** 2) {
    return value >= 1024 ** 3 ? `${(value / 1024 ** 3).toFixed(2)} GiB` : `${(value / 1024 ** 2).toFixed(0)} MiB`;
  }
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

const STATUS_LABEL = {
  pending: "Waiting for approval", approved: "Approved", rejected: "Rejected", blocked: "Blocked by guardrail",
  executing: "Executing", executed: "Executed", failed: "Failed",
};
const badge = (kind, text) => el("span", { class: `badge b-${String(kind).replace(/[^a-z-]/g, "")}` }, text ?? kind);
const statusBadge = (status) => badge(status, STATUS_LABEL[status] || status);
const empty = (text) => el("p", { class: "empty" }, text);
const card = (...children) => el("article", { class: "card" }, children);
const chips = (items) => items.map((item) => el("span", { class: "chip" }, item));
const kv = (rows) => el("dl", { class: "kv" }, rows.filter(Boolean).map(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
const pageHead = (title, subtitle, ...extra) =>
  el("div", { class: "page-head" }, el("div", {}, el("h2", {}, title), subtitle ? el("p", {}, subtitle) : null), extra);

// ---------- dialogs ----------

function openDialog({ title, body = [], fields = [], confirm = "Confirm", confirmClass = "primary" }) {
  return new Promise((resolve) => {
    const error = el("p", { class: "form-error", hidden: true });
    const inputs = fields.map((f) => {
      const id = `f-${f.name}`;
      const input = f.type === "textarea"
        ? el("textarea", { id, name: f.name, maxlength: f.maxlength || 500 })
        : f.type === "select"
          ? el("select", { id, name: f.name }, f.options.map((o) => el("option", { value: o }, o)))
          : el("input", { id, name: f.name, type: f.type || "text", maxlength: f.maxlength || 256,
              autocomplete: f.autocomplete || "off" });
      if (f.value) input.value = f.value;
      return { f, input, node: [el("label", { for: id }, f.label), input] };
    });
    const form = el("form", { method: "dialog" },
      el("h3", {}, title), body,
      inputs.map((i) => i.node),
      error,
      el("div", { class: "actions" },
        el("button", { class: `btn ${confirmClass}`, type: "submit", value: "ok" }, confirm),
        el("button", { class: "btn", type: "button", onclick: () => { dialog.close(); } }, "Cancel")),
    );
    form.addEventListener("submit", (event) => {
      const values = Object.fromEntries(inputs.map((i) => [i.f.name, i.input.value]));
      const problem = inputs.map((i) => i.f.validate?.(i.input.value, values)).find(Boolean);
      if (problem) {
        event.preventDefault();
        error.textContent = problem;
        error.hidden = false;
        return;
      }
      dialog.returnValue = "ok";
      dialog.dataset.values = JSON.stringify(values);
    });
    dialog.replaceChildren(form);
    dialog.returnValue = "";
    dialog.onclose = () => {
      const ok = dialog.returnValue === "ok";
      resolve({ ok, values: ok ? JSON.parse(dialog.dataset.values || "{}") : {} });
    };
    dialog.showModal();
    (inputs[0]?.input || form.querySelector("button[type=submit]")).focus();
  });
}

const minLength = (n) => (v) => (v.length < n ? `At least ${n} characters.` : null);

// ---------- proposal actions ----------

function commandBlock(record) {
  return record.dry_run_command ? el("pre", {}, record.dry_run_command.join(" ")) : null;
}

async function approve(record) {
  const p = record.proposal;
  const { ok } = await openDialog({
    title: "Approve this action?",
    body: [el("p", {}, `${p.action} on ${p.target}. You are approving as ${state.me.username}; this is recorded in the audit log.`),
      el("p", { class: "muted" }, "Command checked by the guardrail:"), commandBlock(record)],
    confirm: "Approve", confirmClass: "success",
  });
  if (!ok) return;
  await act(() => api(`/proposals/${encodeURIComponent(p.id)}/approve`, { method: "POST" }), "Action approved.");
}

async function reject(record) {
  const { ok, values } = await openDialog({
    title: "Reject this action?",
    body: [el("p", {}, `${record.proposal.action} on ${record.proposal.target}. It will never be executed.`)],
    fields: [{ name: "reason", label: "Reason (recorded in the audit log)", type: "textarea",
      validate: (v) => (v.trim() ? null : "Give a short reason.") }],
    confirm: "Reject", confirmClass: "danger",
  });
  if (!ok) return;
  await act(() => api(`/proposals/${encodeURIComponent(record.proposal.id)}/reject`,
    { method: "POST", body: { reason: values.reason.trim() } }), "Action rejected.");
}

function executionMode() {
  const info = state.info || {};
  if (info.execution !== "actuator") return { key: "sim", label: "Execution: simulation (dry-run)" };
  if (info.actuator === "live") return { key: "live", label: "Execution: live (actuator service)" };
  if (info.actuator === "dry-run") return { key: "sim", label: "Execution: actuator in dry-run" };
  return { key: "down", label: "Actuator unreachable" };
}

async function execute(record) {
  const live = executionMode().key === "live";
  const { ok } = await openDialog({
    title: "Execute now?",
    body: [el("p", {}, live
      ? "The actuator service will run this command, then check that the service recovered."
      : "Simulation mode: the command is recorded but nothing is executed."), commandBlock(record)],
    confirm: "Execute", confirmClass: "primary",
  });
  if (!ok) return;
  await act(async () => {
    const result = await api(`/proposals/${encodeURIComponent(record.proposal.id)}/execute`, { method: "POST" });
    if (result.status === "failed") throw new Error(`Execution failed: ${result.result?.output || ""}`);
    return result;
  }, "Action executed.");
}

async function act(fn, success) {
  try {
    await fn();
    toast(success);
  } catch (err) {
    toast(err.message, true);
  }
  await refresh();
}

// ---------- views ----------

function proposalCard(record) {
  const p = record.proposal;
  const result = record.result;
  const buttons = [];
  if (record.status === "pending" && can("proposal:decide")) {
    buttons.push(el("button", { class: "btn success", onclick: () => approve(record) }, "Approve"));
    buttons.push(el("button", { class: "btn danger", onclick: () => reject(record) }, "Reject"));
  }
  if (record.status === "approved" && can("proposal:execute")) {
    buttons.push(el("button", { class: "btn primary", onclick: () => execute(record) }, "Execute"));
  }
  return card(
    el("div", { class: "card-head" }, el("h3", {}, `${p.action} → ${p.target}`), statusBadge(record.status)),
    el("p", {}, p.justification),
    kv([
      ["Source", `${p.source_type === "risk_alert" ? "Risk alert" : "Incident"} ${p.source_id}`],
      Object.keys(p.params).length ? ["Parameters", el("code", {}, JSON.stringify(p.params))] : null,
      ["Evidence", chips(p.evidence_ids)],
      record.decided_by ? ["Decision", `${record.status === "rejected" ? "Rejected" : "Approved"} by ${record.decided_by}, ${fmtTime(record.decided_at)}`] : null,
      record.decision_reason ? ["Reason", record.decision_reason] : null,
      result ? ["Execution", `${result.success ? "Succeeded" : "Failed"} · ${fmtTime(result.executed_at)}`] : null,
      result?.recovery ? ["Recovery", [badge(result.recovery.recovered ? "recovered" : "not-recovered",
        result.recovery.recovered ? "Service recovered" : "Not recovered"), " ", result.recovery.detail]] : null,
    ]),
    record.dry_run_command ? [el("p", { class: "muted" }, "Command (validated by the guardrail)"), commandBlock(record)] : null,
    record.guardrail_reasons.length ? [el("p", { class: "muted" }, "Guardrail reasons"),
      el("ul", { class: "plain" }, record.guardrail_reasons.map((r) => el("li", {}, r)))] : null,
    result?.output ? [el("p", { class: "muted" }, "Output"), el("pre", {}, result.output)] : null,
    buttons.length ? el("div", { class: "actions" }, buttons) : null,
  );
}

const FILTERS = {
  pending: { label: "Pending", match: (r) => r.status === "pending" },
  approved: { label: "Approved", match: (r) => r.status === "approved" || r.status === "executing" },
  done: { label: "Executed", match: (r) => r.status === "executed" || r.status === "failed" },
  closed: { label: "Rejected / blocked", match: (r) => r.status === "rejected" || r.status === "blocked" },
  all: { label: "All", match: () => true },
};

function renderProposals(records) {
  const filter = FILTERS[state.proposalFilter];
  const shown = records.filter(filter.match).reverse();
  const control = el("div", { class: "segmented", role: "group", "aria-label": "Filter" },
    Object.entries(FILTERS).map(([key, f]) => el("button", {
      type: "button", "aria-pressed": String(key === state.proposalFilter),
      onclick: () => { state.proposalFilter = key; refresh(); },
    }, `${f.label} (${records.filter(f.match).length})`)));
  return [
    pageHead("Proposed actions", "Every action comes from allowed_actions.yaml, passed the guardrail, and waits for a human.", control),
    shown.length ? shown.map(proposalCard) : empty(`No ${filter.label.toLowerCase()} proposals.`),
  ];
}

function reportBlock(id) {
  const pre = el("pre", {}, "Loading...");
  const details = el("details", {}, el("summary", {}, "Show the incident report"), pre);
  details.addEventListener("toggle", async () => {
    if (!details.open) return;
    try {
      pre.textContent = await api(`/incidents/${encodeURIComponent(id)}/report`);
    } catch (err) {
      pre.textContent = err.message;
    }
  });
  return details;
}

function causesTable(causes) {
  return el("table", { class: "causes" }, el("tbody", {}, causes.map((c) => el("tr", {},
    el("td", {}, c.service),
    el("td", { class: "score" }, el("div", { class: "bar" }, el("span", { style: { width: `${Math.round(c.score * 100)}%` } }))),
    el("td", {}, `${Math.round(c.score * 100)} % · ${c.reason}`)))));
}

function incidentCard(i, compact = false) {
  return card(
    el("div", { class: "card-head" }, el("h3", {}, `Incident on ${i.probable_causes[0]?.service ?? "?"}`),
      el("span", { class: "muted" }, fmtTime(i.detected_at))),
    el("p", { class: "muted" }, `${i.alerts_count} alert(s) grouped · services affected: `, chips(i.services_affected)),
    el("p", { class: "muted" }, "Most probable causes"),
    causesTable(i.probable_causes),
    !compact && i.recent_changes.length ? [el("p", { class: "muted" }, "Recent changes"),
      el("ul", { class: "plain" }, i.recent_changes.map((c) => el("li", {}, c)))] : null,
    compact ? null : [reportBlock(i.id), el("div", { class: "actions" }, el("a", {
      class: "btn small", href: `/incidents/${encodeURIComponent(i.id)}/report`,
      download: `incident-${i.id.replace(/[^A-Za-z0-9._-]/g, "_")}.md`,
    }, "Download report (.md)"))],
    el("p", { class: "muted mono" }, i.id),
  );
}

function renderIncidents(incidents) {
  return [pageHead("Incidents", "Detected by Sentinel: related alerts grouped into one incident, with the three most probable causes."),
    incidents.length ? incidents.map((i) => incidentCard(i)) : empty("No incidents.")];
}

function alertCard(a) {
  const ratio = a.threshold ? Math.min(1, a.current_value / a.threshold) : 0;
  const range = a.time_to_saturation_low !== null && a.time_to_saturation_high !== null
    ? `between ${fmtMinutes(a.time_to_saturation_low)} and ${fmtMinutes(a.time_to_saturation_high)}` : "";
  return card(
    el("div", { class: "card-head" }, el("h3", {}, `${a.service} · ${a.resource}`), el("span", { class: "muted" }, fmtTime(a.created_at))),
    el("p", {}, el("strong", {}, `Saturation in about ${fmtMinutes(a.time_to_saturation_minutes)}`), range ? ` (80 % range: ${range})` : ""),
    el("div", { class: `bar${ratio > 0.85 ? " danger" : ""}` }, el("span", { style: { width: `${Math.round(ratio * 100)}%` } })),
    el("p", { class: "muted" }, `Current ${fmtValue(a.current_value, a.resource)} · threshold ${fmtValue(a.threshold, a.resource)} (${Math.round(ratio * 100)} %)`),
    el("p", { class: "muted mono" }, a.id),
  );
}

function renderAlerts(alerts) {
  return [pageHead("Risk alerts", "Forecast by Oracle: raised only when there is still time to act."),
    alerts.length ? alerts.map(alertCard) : empty("No risk alerts.")];
}

function evidenceDetails(id) {
  const pre = el("pre", {}, "Loading...");
  const details = el("details", {}, el("summary", { class: "mono" }, id), pre);
  details.addEventListener("toggle", async () => {
    if (!details.open) return;
    try {
      const ev = await api(`/evidence/${encodeURIComponent(id)}`);
      pre.textContent = JSON.stringify({ tool: ev.tool, params: ev.params, result: ev.result }, null, 2);
    } catch (err) {
      pre.textContent = err.message;
    }
  });
  return details;
}

function verificationBadge(incidentId) {
  const holder = el("span", {}, badge("info", "Checking..."));
  api(`/diagnoses/${encodeURIComponent(incidentId)}/verification`)
    .then((v) => holder.replaceChildren(v.verified
      ? badge("verified", "Verified by replaying the evidence")
      : badge("unverified", `${v.rejected_claims.length} claim(s) rejected`)))
    .catch(() => holder.replaceChildren(badge("info", "Verification not recorded")));
  return holder;
}

function renderDiagnoses(diagnoses) {
  return [pageHead("Diagnoses", "Written by the Investigator agent. Every claim cites evidence, replayed by the verifier."),
    diagnoses.length ? diagnoses.slice().reverse().map((d) => card(
      el("div", { class: "card-head" }, el("h3", {}, `Root cause: ${d.root_cause_service}`), badge(d.confidence, `${d.confidence} confidence`)),
      el("p", {}, d.root_cause_summary),
      el("p", {}, verificationBadge(d.incident_id)),
      el("p", { class: "muted" }, "Claims and their evidence"),
      el("ul", { class: "plain" }, d.claims.map((c) => el("li", {}, c.statement, c.evidence_ids.map(evidenceDetails)))),
      el("p", { class: "muted mono" }, `Incident ${d.incident_id}`),
    )) : empty("No diagnoses yet.")];
}

const EVENT_LABEL = {
  submitted: "Proposal submitted", blocked: "Blocked by guardrail", blocked_at_approval: "Blocked at approval",
  approved: "Approved", rejected: "Rejected", executed: "Executed", failed: "Execution failed",
  execution_unavailable: "Actuator unavailable", login: "Signed in", login_failed: "Failed sign-in",
  login_blocked: "Sign-in blocked", logout: "Signed out", password_changed: "Password changed",
  user_created: "Account created", user_updated: "Account updated",
};

function renderAudit(events) {
  const rows = events.slice().reverse().map((e) => el("tr", {},
    el("td", {}, fmtTime(e.at)), el("td", {}, EVENT_LABEL[e.event] || e.event), el("td", {}, e.actor ?? ""),
    el("td", { class: "mono" }, e.proposal_id || "—"), el("td", {}, e.detail)));
  return [pageHead("Audit log", "Every submission, decision, execution and sign-in, with the identity that made it."),
    events.length ? el("table", { class: "table" },
      el("thead", {}, el("tr", {}, ["Time", "Event", "Who", "Proposal", "Detail"].map((h) => el("th", {}, h)))),
      el("tbody", {}, rows)) : empty("No events yet.")];
}

async function newUser() {
  const { ok, values } = await openDialog({
    title: "New account",
    fields: [
      { name: "username", label: "Username (lowercase, 3 to 32 characters)", validate: (v) => (/^[a-z0-9][a-z0-9._-]{2,31}$/.test(v.trim().toLowerCase()) ? null : "Invalid username.") },
      { name: "role", label: "Role", type: "select", options: ["viewer", "operator", "admin"] },
      { name: "password", label: "Temporary password (12 characters minimum)", type: "password", autocomplete: "new-password", validate: minLength(12) },
    ],
    confirm: "Create account",
  });
  if (!ok) return;
  await act(() => api("/users", { method: "POST", body: { username: values.username.trim().toLowerCase(), role: values.role, password: values.password } }), "Account created.");
}

async function resetPassword(user) {
  const { ok, values } = await openDialog({
    title: `New password for ${user.username}`,
    body: [el("p", { class: "muted" }, "Their open sessions are closed.")],
    fields: [{ name: "password", label: "New password (12 characters minimum)", type: "password", autocomplete: "new-password", validate: minLength(12) }],
    confirm: "Set password",
  });
  if (!ok) return;
  await act(() => api(`/users/${encodeURIComponent(user.username)}`, { method: "PATCH", body: { password: values.password } }), "Password updated.");
}

function renderUsers(users) {
  const rows = users.map((u) => {
    const self = u.username === state.me.username;
    const role = el("select", { class: "inline", disabled: self, "aria-label": `Role of ${u.username}` },
      ["viewer", "operator", "admin"].map((r) => el("option", { value: r, selected: r === u.role }, r)));
    role.addEventListener("change", () => act(() => api(`/users/${encodeURIComponent(u.username)}`,
      { method: "PATCH", body: { role: role.value } }), "Role updated."));
    return el("tr", {},
      el("td", {}, el("strong", {}, u.username), self ? " (you)" : ""),
      el("td", {}, role),
      el("td", {}, u.disabled ? badge("blocked", "Disabled") : badge("executed", "Active")),
      el("td", {}, u.last_login ? fmtTime(u.last_login) : "never"),
      el("td", {}, el("div", { class: "actions" },
        el("button", { class: "btn small", disabled: self, onclick: () => act(() => api(`/users/${encodeURIComponent(u.username)}`,
          { method: "PATCH", body: { disabled: !u.disabled } }), u.disabled ? "Account enabled." : "Account disabled.") },
        u.disabled ? "Enable" : "Disable"),
        el("button", { class: "btn small", onclick: () => resetPassword(u) }, "Reset password"))));
  });
  return [pageHead("Accounts", "Viewer: read only. Operator: approves, rejects and executes. Admin: also manages accounts.",
    el("button", { class: "btn primary", onclick: newUser }, "New account")),
  el("table", { class: "table" },
    el("thead", {}, el("tr", {}, ["Username", "Role", "Status", "Last sign-in", ""].map((h) => el("th", {}, h)))),
    el("tbody", {}, rows))];
}

function tile(label, value, tab, attention = false) {
  return el("button", { class: `tile${attention ? " attention" : ""}`, type: "button", onclick: () => go(tab) },
    el("div", { class: "label" }, label), el("div", { class: "value" }, value));
}

function renderOverview([proposals, incidents, alerts, diagnoses]) {
  const pending = proposals.filter((r) => r.status === "pending");
  const executed = proposals.filter((r) => r.status === "executed");
  return [
    pageHead(`Hello ${state.me.username}`, can("proposal:decide")
      ? "Here is what needs your attention." : "Read-only access: you can follow incidents, diagnoses and decisions."),
    el("div", { class: "grid tiles" },
      tile("Waiting for approval", pending.length, "proposals", pending.length > 0),
      tile("Incidents", incidents.length, "incidents"),
      tile("Risk alerts", alerts.length, "alerts"),
      tile("Diagnoses", diagnoses.length, "diagnoses"),
      tile("Actions executed", executed.length, "proposals")),
    el("h3", { class: "section-title" }, "Waiting for a decision"),
    pending.length ? pending.slice().reverse().slice(0, 3).map(proposalCard) : empty("Nothing to decide right now."),
    el("div", { class: "grid two-col" },
      el("div", {}, el("h3", { class: "section-title" }, "Latest incident"),
        incidents.length ? incidentCard(incidents[0], true) : empty("No incidents.")),
      el("div", {}, el("h3", { class: "section-title" }, "Latest risk alert"),
        alerts.length ? alertCard(alerts[0]) : empty("No risk alerts."))),
  ];
}

const TABS = {
  overview: { label: "Overview", load: () => Promise.all(["/proposals", "/incidents", "/alerts", "/diagnoses"].map((p) => api(p))), render: renderOverview },
  proposals: { label: "Actions", load: () => api("/proposals"), render: renderProposals, count: "pending" },
  incidents: { label: "Incidents", load: () => api("/incidents"), render: renderIncidents },
  alerts: { label: "Risk alerts", load: () => api("/alerts"), render: renderAlerts },
  diagnoses: { label: "Diagnoses", load: () => api("/diagnoses"), render: renderDiagnoses },
  audit: { label: "Audit log", load: () => api("/audit"), render: renderAudit, permission: "audit" },
  users: { label: "Accounts", load: () => api("/users"), render: renderUsers, permission: "users:manage" },
};

function buildNav() {
  nav.replaceChildren(...Object.entries(TABS)
    .filter(([, tab]) => !tab.permission || can(tab.permission))
    .map(([key, tab]) => {
      const count = tab.count ? state.counts[tab.count] : undefined;
      return el("button", { type: "button", "aria-current": key === state.tab ? "page" : false, onclick: () => go(key) },
        el("span", {}, tab.label),
        count ? el("span", { class: `count${count > 0 ? " hot" : ""}` }, count) : null);
    }));
}

function go(tab) {
  state.tab = tab;
  if (tab === "proposals" && !state.counts.pending) state.proposalFilter = "all";
  refresh().then(() => view.focus());
}

async function refresh() {
  try {
    const [data, pending] = await Promise.all([TABS[state.tab].load(), api("/proposals?status=pending")]);
    state.counts.pending = pending.length;
    view.replaceChildren(...[TABS[state.tab].render(data)].flat(Infinity).filter(Boolean));
  } catch (err) {
    toast(err.message, true);
  }
  buildNav();
}

async function changePassword() {
  const { ok, values } = await openDialog({
    title: "Change your password",
    fields: [
      { name: "current", label: "Current password", type: "password", autocomplete: "current-password", validate: (v) => (v ? null : "Enter your current password.") },
      { name: "next", label: "New password (12 characters minimum)", type: "password", autocomplete: "new-password", validate: minLength(12) },
      { name: "again", label: "New password again", type: "password", autocomplete: "new-password", validate: (v, all) => (v === all.next ? null : "The two passwords differ.") },
    ],
    confirm: "Change password",
  });
  if (!ok) return;
  try {
    await api("/auth/password", { method: "POST", body: { current_password: values.current, new_password: values.next } });
    toast("Password changed. Your other sessions were closed.");
  } catch (err) {
    toast(err.message, true);
  }
}

async function start() {
  state.me = await api("/auth/me");
  state.info = await api("/info");
  document.querySelector("#user-name").textContent = state.me.username;
  document.querySelector("#user-role").textContent = state.me.role;
  const mode = document.querySelector("#mode");
  const current = executionMode();
  mode.textContent = current.label;
  mode.className = `mode ${current.key}`;
  document.querySelector("#btn-logout").addEventListener("click", async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => null);
    window.location.assign("/login");
  });
  document.querySelector("#btn-password").addEventListener("click", changePassword);
  await refresh();
  // Live view: refresh every 15 s, unless the user is reading a panel or answering a dialog.
  setInterval(() => {
    if (!dialog.open && !document.querySelector("details[open]") && document.visibilityState === "visible") refresh();
  }, 15000);
}

start().catch((err) => toast(err.message, true));
