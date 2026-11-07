// FF-07-R009: a ledger share opens here, signed in, instead of the raw API address (which has no token and answers 401).
// The server decides what's shown, redactions included: this page lays out what it's given and never fills a gap.
import React, { useEffect, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import BackLink from "../components/BackLink";
import UnavailableState from "../components/UnavailableState";

const LISTS = [
  ["Medications", (v) => v.health?.medications],
  ["Vet records", (v) => v.health?.vet_records],
  ["Injuries", (v) => v.health?.injuries],
  ["Wellness checks", (v) => v.health?.wellness],
  ["Farrier history", (v) => v.farrier_history],
  ["Provider visit notes", (v) => v.provider_visit_notes],
  ["Daily checks", (v) => v.daily_checks],
  ["Open alerts", (v) => v.alerts],
  ["Equipment", (v) => v.equipment],
  ["Service providers", (v) => v.service_providers],
];
const TITLE_FIELDS = ["name", "title", "service_type", "type", "category", "provider_name", "kind"];
const DATE_FIELDS = ["date", "checked_at", "created_at", "start_date", "occurred_at"];
const DETAIL_FIELDS = ["dosage", "frequency", "description", "notes", "summary", "status", "vet_name", "farrier_name"];
const first = (row, fields) => fields.map((f) => row?.[f]).find((value) => typeof value === "string" && value.trim());

function Row({ row }) {
  const title = first(row, TITLE_FIELDS) || "Record";
  const when = first(row, DATE_FIELDS);
  const details = DETAIL_FIELDS.filter((f) => typeof row?.[f] === "string" && row[f].trim() && row[f] !== title).map((f) => row[f]);
  return (
    <li className="py-2 border-b border-equine-hairline last:border-0">
      <div className="text-equine-ink">{title}{when ? <span className="text-equine-inkMuted"> · {fmtDate(when)}</span> : null}</div>
      {details.length > 0 && <div className="text-[13px] text-equine-inkMuted">{details.join(" · ")}</div>}
    </li>
  );
}

export default function GrantedLedgerView() {
  const { horseId } = useParams();
  const [params] = useSearchParams();
  const grantId = params.get("grant_id");
  const [view, setView] = useState(null);
  const [state, setState] = useState("loading");   // loading | ready | unavailable | failed
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    setState("loading");
    api.get(`/horses/${encodeURIComponent(horseId)}/ledger-view`, grantId ? { params: { grant_id: grantId } } : undefined)
      .then((r) => { if (live) { setView(r.data); setState("ready"); } })
      .catch((e) => { if (live) setState([403, 404].includes(e?.response?.status) ? "unavailable" : "failed"); });
    return () => { live = false; };
  }, [horseId, grantId, attempt]);

  if (state === "loading") return <div className="p-6 text-equine-inkMuted" data-testid="ledger-view-loading">Loading…</div>;
  if (state === "unavailable") {
    return <div className="max-w-3xl mx-auto px-4 py-8"><BackLink /><UnavailableState testid="ledger-view-unavailable"
      message="This ledger share has ended, or it isn't yours to open." /></div>;
  }
  if (state === "failed") {
    return (
      <div className="max-w-3xl mx-auto px-4 py-8 space-y-3" data-testid="ledger-view-failed">
        <BackLink />
        <p role="alert" className="text-equine-ink">This ledger couldn&apos;t be loaded.</p>
        <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
      </div>
    );
  }
  const name = view?.identity?.name || "This horse";
  const redactions = view?.redactions_applied || [];
  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="ledger-view-page">
      <BackLink />
      <header className="space-y-1">
        <div className="label-eyebrow">{view?.preview ? "Preview of a ledger share" : "Shared ledger"}</div>
        <h1 className="text-3xl font-serif text-equine-ink">{name}</h1>
        {view?.preview && <p className="text-[13px] text-equine-inkMuted" data-testid="ledger-view-preview">This is what the person you shared it with sees.</p>}
        {view?.generated_at && <p className="text-[13px] text-equine-inkMuted">As of {fmtDate(view.generated_at)}</p>}
      </header>
      <div className="equine-card p-4 text-[13px] text-equine-ink space-y-1" data-testid="ledger-view-notice">
        <p>{view?.material_records_notice}</p>
        <p className="text-equine-inkMuted">{redactions.length ? `Hidden in this share: ${redactions.join(", ")}.` : "Nothing is hidden in this share."}</p>
      </div>
      {LISTS.map(([label, pick]) => {
        const rows = pick(view || {});
        if (!Array.isArray(rows) || rows.length === 0) return null;
        return (
          <section key={label} className="equine-card p-4" data-testid={`ledger-view-${label.toLowerCase().replace(/ /g, "-")}`}>
            <h2 className="font-display text-xl text-equine-ink mb-2">{label}</h2>
            <ul>{rows.map((row, i) => <Row key={row?.id || i} row={row} />)}</ul>
          </section>
        );
      })}
    </div>
  );
}
