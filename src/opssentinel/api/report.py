"""Incident report built only from recorded data (BF-11).

No model is called here. Free text coming from agents or logs is untrusted:
it is escaped and collapsed to one line, or placed in a code fence that its
content cannot close.
"""

import json
import re
from datetime import UTC, datetime
from typing import Any

from opssentinel.contracts import Diagnosis, Evidence, Incident, VerificationResult

from .store import AuditEvent, ProposalRecord

MAX_INLINE_CHARS = 500
MAX_BLOCK_CHARS = 4000

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>#])")
_BACKTICK_RUN = re.compile(r"`+")

EVENT_LABELS = {
    "submitted": "submitted, waiting for a human decision",
    "blocked": "blocked by the guardrail",
    "blocked_at_approval": "blocked by the guardrail at approval time",
    "approved": "approved",
    "rejected": "rejected",
}

# These come from the actuator result, so the audit copies are skipped.
RESULT_EVENTS = {"executed", "failed"}

DATA_LIMITS = [
    "## Data limits",
    "",
    ("- This report is assembled by code from recorded data only. The diagnosis "
    "text itself was written by the Investigator agent."),
    "- The diagnosis has no timestamp, so it is shown outside the timeline.",
    ("- The API checked that cited evidence exists when the diagnosis was stored. "
        "The verifier's verdict is shown when it was recorded."),
    ("- Data is held in memory: the report reflects what the API has recorded "
    "since its last start."),
    
]


# ---------- formatting helpers ----------


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _fmt(moment: datetime) -> str:
    return _utc(moment).strftime("%Y-%m-%d %H:%M:%S UTC")


def _one_line(value: object) -> str:
    text = " ".join(str(value).split())
    if len(text) > MAX_INLINE_CHARS:
        text = text[:MAX_INLINE_CHARS] + "..."
    return text


def _inline(value: object) -> str:
    """Free text: one line, Markdown characters escaped."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", _one_line(value))


def _code(value: object) -> str:
    """Inline code span whose delimiter the content cannot close."""
    text = _one_line(value)
    if not text:
        return "(empty)"
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _ids(values: list[str]) -> str:
    return ", ".join(_code(v) for v in values)


def _block(text: str, lang: str = "") -> str:
    if len(text) > MAX_BLOCK_CHARS:
        text = text[:MAX_BLOCK_CHARS] + "\n... [truncated]"
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=str)


# ---------- data selection ----------


def _linked(incident: Incident, records: list[ProposalRecord]) -> list[ProposalRecord]:
    return [
        r
        for r in records
        if r.proposal.source_type == "incident" and r.proposal.source_id == incident.id
    ]


def _cited_ids(diagnosis: Diagnosis | None, linked: list[ProposalRecord]) -> list[str]:
    ids: list[str] = []
    if diagnosis is not None:
        for claim in diagnosis.claims:
            ids.extend(claim.evidence_ids)
    for record in linked:
        ids.extend(record.proposal.evidence_ids)
    return list(dict.fromkeys(ids))


# ---------- sections ----------


def _summary(
    incident: Incident, diagnosis: Diagnosis | None, linked: list[ProposalRecord]
) -> list[str]:
    if diagnosis is None:
        cause = "none recorded"
    else:
        cause = (
            f"{_code(diagnosis.root_cause_service)} "
            f"(confidence: {diagnosis.confidence})"
        )
    return [
        "## Summary",
        "",
        f"- Incident: {_code(incident.id)}",
        f"- Detected: {_fmt(incident.detected_at)}",
        f"- Services affected: {_ids(incident.services_affected)}",
        f"- Grouped alerts: {incident.alerts_count}",
        f"- Diagnosed root cause: {cause}",
        f"- Actions proposed: {len(linked)}",
    ]


def _causes(incident: Incident) -> list[str]:
    lines = ["## Probable causes (Sentinel)", ""]
    for cause in incident.probable_causes:
        pct = round(cause.score * 100)
        lines.append(f"- {_code(cause.service)} ({pct}%): {_inline(cause.reason)}")
    if incident.recent_changes:
        lines += ["", "Recent changes:", ""]
        lines += [f"- {_inline(change)}" for change in incident.recent_changes]
    return lines


def _timeline(
    incident: Incident,
    cited: list[str],
    evidence: dict[str, Evidence],
    linked: list[ProposalRecord],
    audit: list[AuditEvent],
) -> list[str]:
    events: list[tuple[datetime, str]] = [
        (
            _utc(incident.detected_at),
            (f"Incident detected: {incident.alerts_count} grouped alert(s), "
            f"services affected: {_ids(incident.services_affected)}"),
        )
    ]
    for evidence_id in cited:
        item = evidence.get(evidence_id)
        if item is not None:
            events.append(
                (
                    _utc(item.collected_at),
                    f"Evidence {_code(item.id)} collected with {_code(item.tool)}",
                )
            )
    for record in linked:
        proposal = record.proposal
        label = f"{_code(proposal.id)} ({_code(proposal.action)} on {_code(proposal.target)})"
        for entry in audit:
            if entry.proposal_id != proposal.id or entry.event in RESULT_EVENTS:
                continue
            text = f"Proposal {label}: {EVENT_LABELS.get(entry.event, _inline(entry.event))}"
            if entry.actor:
                text += f" by {_inline(entry.actor)}"
            if entry.detail:
                text += f" ({_inline(entry.detail)})"
            events.append((_utc(entry.at), text))
        result = record.result
        if result is not None:
            outcome = "succeeded" if result.success else "failed"
            text = f"Proposal {label}: executed, {outcome}"
            if result.recovery is not None:
                state = "recovered" if result.recovery.recovered else "not recovered"
                text += f"; recovery check: {state}"
            events.append((_utc(result.executed_at), text))
    events.sort(key=lambda item: item[0])
    lines = ["## Timeline", ""]
    lines += [f"- **{_fmt(moment)}**: {text}" for moment, text in events]
    return lines


def _ref(evidence_id: str, evidence: dict[str, Evidence]) -> str:
    suffix = "" if evidence_id in evidence else " (not recorded)"
    return _code(evidence_id) + suffix


def _diagnosis(
    diagnosis: Diagnosis | None,
    evidence: dict[str, Evidence],
    verification: VerificationResult | None,
) -> list[str]:
    lines = ["## Diagnosis", ""]
    if diagnosis is None:
        return [*lines, "No diagnosis recorded."]
    lines += [
        f"- Root cause service: {_code(diagnosis.root_cause_service)}",
        f"- Confidence: {diagnosis.confidence}",
        f"- Summary: {_inline(diagnosis.root_cause_summary)}",
    ]
    if verification is None:
        lines.append("- Verification: not recorded")
    else:
        state = "passed" if verification.verified else "failed"
        lines.append(f"- Verification: {state}")
        if verification.details:
            lines.append(f"- Verifier notes: {_inline(verification.details)}")
        if verification.rejected_claims:
            lines += ["", "Claims rejected by the verifier:", ""]
            lines += [f"- {_inline(claim)}" for claim in verification.rejected_claims]
    lines += ["", "Claims and their evidence:", ""]
    for number, claim in enumerate(diagnosis.claims, start=1):
        refs = ", ".join(_ref(e, evidence) for e in claim.evidence_ids)
        lines.append(f"{number}. {_inline(claim.statement)} (evidence: {refs})")
    return lines

def _evidence_section(cited: list[str], evidence: dict[str, Evidence]) -> list[str]:
    lines = ["## Evidence", ""]
    if not cited:
        return [*lines, "No evidence is cited for this incident."]
    for evidence_id in cited:
        item = evidence.get(evidence_id)
        lines += [f"### {_code(evidence_id)}", ""]
        if item is None:
            lines += ["Not found in the evidence store.", ""]
            continue
        lines += [
            f"- Tool: {_code(item.tool)}",
            f"- Collected: {_fmt(item.collected_at)}",
            "",
            "Parameters:",
            "",
            _block(_json(item.params), "json"),
            "",
            "Result:",
            "",
            _block(_json(item.result), "json"),
            "",
        ]
    return lines


def _actions(linked: list[ProposalRecord]) -> list[str]:
    lines = ["## Actions", ""]
    if not linked:
        return [*lines, "No action was proposed for this incident."]
    for record in linked:
        proposal = record.proposal
        lines += [
            f"### {_code(proposal.id)}: {_code(proposal.action)} on {_code(proposal.target)}",
            "",
            f"- Status: {record.status}",
            f"- Justification: {_inline(proposal.justification)}",
            f"- Evidence: {_ids(proposal.evidence_ids)}",
        ]
        if proposal.params:
            lines.append(f"- Parameters: {_code(_json(proposal.params))}")
        if record.dry_run_command:
            lines.append(f"- Dry-run command: {_code(' '.join(record.dry_run_command))}")
        if record.guardrail_reasons:
            reasons = "; ".join(_inline(r) for r in record.guardrail_reasons)
            lines.append(f"- Guardrail reasons: {reasons}")
        if record.decided_by:
            when = f" at {_fmt(record.decided_at)}" if record.decided_at else ""
            why = f" ({_inline(record.decision_reason)})" if record.decision_reason else ""
            lines.append(f"- Decided by {_inline(record.decided_by)}{when}{why}")
        result = record.result
        if result is not None:
            state = "success" if result.success else "failure"
            lines.append(f"- Result: {state} at {_fmt(result.executed_at)}")
            if result.recovery is not None:
                recovered = "recovered" if result.recovery.recovered else "not recovered"
                detail = f" ({_inline(result.recovery.detail)})" if result.recovery.detail else ""
                lines.append(f"- Recovery check: {recovered}{detail}")
            if result.output:
                lines += ["", "Output:", "", _block(result.output)]
        lines.append("")
    return lines


# ---------- entry point ----------


def build_incident_report(
    incident: Incident,
    diagnosis: Diagnosis | None,
    evidence: dict[str, Evidence],
    records: list[ProposalRecord],
    audit: list[AuditEvent],
    now: datetime | None = None,
    verification: VerificationResult | None = None,
) -> str:
    linked = _linked(incident, records)
    cited = _cited_ids(diagnosis, linked)
    header = [
        f"# Incident report {_code(incident.id)}",
        "",
        f"Generated {_fmt(now or datetime.now(UTC))}.",
    ]
    sections = [
        header,
        _summary(incident, diagnosis, linked),
        _causes(incident),
        _timeline(incident, cited, evidence, linked, audit),
        _diagnosis(diagnosis, evidence, verification),
        _evidence_section(cited, evidence),
        _actions(linked),
        DATA_LIMITS,
    ]
    return "\n\n".join("\n".join(section) for section in sections) + "\n"