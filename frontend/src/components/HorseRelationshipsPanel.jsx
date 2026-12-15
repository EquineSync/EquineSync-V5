import React, { useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { StatusPill } from "./Primitives";

// FF-07-R001: everyone the horse is related to, in one read: owners,
// custodians, lessees, ledger grantees and providers, current, pending and
// past, each with what it allows. Read only; seeing a relationship gives no
// authority. Hidden when the viewer may not read it.

const TYPE_LABEL = {
  owner: "Owners", custodian: "Custodians", lessee: "Lessees", ledger_grantee: "Ledger access", provider: "Providers",
};
const ORDER = ["owner", "custodian", "lessee", "ledger_grantee", "provider"];
const STATUS_TONE = { current: "success", pending: "warning", suspended: "warning", historical: "neutral" };
const STATUS_LABEL = { current: "Current", pending: "Pending", suspended: "Suspended", historical: "Past" };
const AUTHORITY_LABEL = {
  grant_access: "gives access", revoke_access: "ends access", set_listing: "sets the listing",
  approve_transfer_of_care: "approves a transfer of care", revoke_own_grants: "ends access they gave",
  read_ledger: "reads the ledger", read_horse: "reads the horse", request_care: "requests care", read: "reads only",
};

const who = (person) => person?.name || person?.invited_as || (person?.withheld ? `Not shown (${person.withheld})` : null)
  || (person?.role === "facility" ? "The barn" : "Not named");
// One entry per person and record: two owners can share a record, so the person is part of the id.
const entryId = (r) => `${r.source_record}:${r.person?.id || r.person?.invited_as || "none"}`;

// showUnavailable: where the page asked for this panel, a refused read says so instead of leaving an empty card.
// showFailure: a read that failed for another reason says so (a page may ask for this alone, FF-07-R009).
export default function HorseRelationshipsPanel({ horseId, showUnavailable = false, showFailure = showUnavailable }) {
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);   // "refused" or "failed"
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setData(null);
    setFailure(null);
    api.get(`/horses/${horseId}/relationships`)
      .then((r) => { if (active) setData(r.data); })
      .catch((e) => { if (active) { setData(null); setFailure([403, 404].includes(e?.response?.status) ? "refused" : "failed"); } });
    return () => { active = false; };
  }, [horseId, attempt]);
  if (failure === "refused" && showUnavailable) {
    return <p className="text-[13px] text-equine-inkMuted" data-testid="horse-relationships-unavailable">This horse&apos;s relationships aren&apos;t available to you.</p>;
  }
  if (failure === "failed" && showFailure) {
    return (
      <p className="text-[13px] text-equine-inkMuted" data-testid="horse-relationships-failed">
        This horse&apos;s relationships couldn&apos;t be loaded.{" "}
        <button type="button" className="underline min-h-[44px]" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
      </p>
    );
  }
  if (!Array.isArray(data?.items)) return null;
  const groups = ORDER.map((type) => [type, data.items.filter((i) => i.type === type)]).filter(([, rows]) => rows.length);
  return (
    <div data-testid="horse-relationships-panel">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <div className="label-eyebrow">Relationships</div>
        <div className="text-[11.5px] text-equine-inkMuted" data-testid="horse-relationships-generated">As of {fmtDate(data.generated_at)}</div>
      </div>
      {groups.length === 0 && <div className="text-[13px] text-equine-inkMuted">No relationships recorded.</div>}
      {groups.map(([type, rows]) => (
        <section key={type} className="mb-3" data-testid={`horse-relationships-${type}`}>
          <h3 className="text-[12px] text-equine-inkMuted mb-1">{TYPE_LABEL[type] || type}</h3>
          <ul className="space-y-1.5">
            {rows.map((r, i) => (
              <li key={`${entryId(r)}#${i}`} className="text-[13px]" data-testid={`horse-relationship-${entryId(r)}`}>
                <span className="text-equine-ivory">{who(r.person)}</span>
                {" "}<StatusPill tone={STATUS_TONE[r.status] || "neutral"}>{STATUS_LABEL[r.status] || r.status}</StatusPill>
                <div className="text-[11.5px] text-equine-inkMuted">
                  {r.scope?.length ? `${r.scope.join(", ")}. ` : ""}
                  {r.since ? `Since ${fmtDate(r.since)}. ` : ""}
                  {r.until ? `${r.status === "historical" ? "Ended" : "Until"} ${fmtDate(r.until)}. ` : ""}
                  {r.authority?.length ? `It ${r.authority.map((a) => AUTHORITY_LABEL[a] || a).join(", ")}.` : "It allows nothing now."}
                </div>
                {r.note && <div className="text-[11.5px] text-equine-inkMuted">{r.note}</div>}
              </li>
            ))}
          </ul>
        </section>
      ))}
      <div className="text-[11.5px] text-equine-inkMuted" data-testid="horse-relationships-notice">{data.notice}</div>
    </div>
  );
}
