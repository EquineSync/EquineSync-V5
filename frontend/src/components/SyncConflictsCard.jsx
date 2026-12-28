// WS-D4 (FD-2026-09-20-06): queued field writes the server held on arrival
// because a matching record already existed. Nothing was duplicated; a staff
// member decides. Barn management (admin, barn owner, barn manager) resolves; other staff see the list.
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a failed read says so with Try again, never "nothing held"; a refused
// one shows nothing; a failed refresh after a decision keeps the rows, with the time they are from; each read says when
// it was made, on the barn's clock (`timezone`, from Today's own read).
// FF-39-R006 D4: the list names the fields that differ; Compare Values reads one held write's values beside its record's
// (server: GET /sync-conflicts/{id}/comparison, barn staff who may read the record). A decision on a held change names
// the check version this screen showed, and a refusal because another review moved it on reads the list again.
import React, { useMemo, useState } from "react";
import { api, fmtDateTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useWidgetRead, { isText, isTextList, listWhere } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";

const KIND_LABEL = { daily_check: "Daily check", medication_log: "Medication note", incident: "Incident report",
  daily_check_amend: "Daily check change" };
// FF-39-R006 D5: a change to one check that arrived after a newer edit. It is kept out or applied to that check; there is
// no second record, so "both were real" is not a decision for it (core/field_reliability.decisions_for).
const isChange = (c) => c.kind === "daily_check_amend";
// A label only for a kind of its own, never one every object inherits ("__proto__"); else the kind as it came.
const kindLabel = (kind) => (Object.prototype.hasOwnProperty.call(KIND_LABEL, kind) ? KIND_LABEL[kind] : kind);
const RESOLVER_ROLES = new Set(["admin", "barn_owner", "barn_manager"]);  // barn_scope.is_barn_management
// Its rows, each a record with its own id, or a failed read (never a row the card cannot show).
const pick = listWhere((c) => isText(c.kind) && isText(c.item_label) && isTextList(c.differences) && isText(c.queued_at));
const EDITED_SINCE_HOLD = "This check was edited after this change was held, so it cannot be applied. Choose Keep Existing.";

// D14 (Q54): "Held change made {time} by {name}." or, without a name, "Held change made {time}."; nothing without a time.
const heldLine = (d) => (!d.held_at ? ""
  : `Held change made ${fmtDateTime(d.held_at)}${d.held_by_name ? ` by ${d.held_by_name}.` : "."}`);

// A held or recorded value as words: a section of a check reads as its parts.
const shown = (value) => {
  if (value === null || value === undefined || value === "") return "Not set";
  if (value === true) return "Yes";
  if (value === false) return "No";
  if (Array.isArray(value)) return value.length ? value.map(shown).join(", ") : "Not set";
  if (typeof value === "object") {
    const parts = Object.entries(value).map(([k, v]) => `${k}: ${shown(v)}`);
    return parts.length ? parts.join("; ") : "Not set";
  }
  return String(value);
};

export default function SyncConflictsCard({ horseId = null, title = "Held for Review", timezone }) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);   // a decision that could not be saved
  const [compared, setCompared] = useState({});   // row id -> { status: "loading" | "failed" | "shown", data }
  const canResolve = RESOLVER_ROLES.has(String(user?.role || "").toLowerCase());
  const config = useMemo(() => ({ params: horseId ? { status: "open", horse_id: horseId } : { status: "open" } }), [horseId]);
  const [read, load, drop, hear] = useWidgetRead("/sync-conflicts", pick, config);

  const forget = (id) => setCompared((prev) => { const next = { ...prev }; delete next[id]; return next; });

  const compare = async (id) => {
    if (compared[id]?.status === "shown") { forget(id); return; }   // the button closes what it opened
    setCompared((prev) => ({ ...prev, [id]: { status: "loading" } }));
    try {
      const { data } = await api.get(`/sync-conflicts/${id}/comparison`);
      setCompared((prev) => ({ ...prev, [id]: { status: "shown", data } }));
    } catch (e) {
      if (hear(e, id)) { forget(id); return; }   // signed out, refused or gone: the list's own answer says so
      setCompared((prev) => ({ ...prev, [id]: { status: "failed" } }));
    }
  };

  // The version this screen shows for a held change: the comparison's when it is open, else the list's.
  const shownVersion = (c) => {
    const data = compared[c.id]?.data;
    return data && Object.prototype.hasOwnProperty.call(data, "existing_amended_at") ? data.existing_amended_at
      : c.existing_amended_at;
  };

  const resolve = async (c, decision) => {
    const id = c.id;
    setBusy(id);
    try {
      await api.post(`/sync-conflicts/${id}/resolve`,
        isChange(c) ? { decision, existing_amended_at: shownVersion(c) ?? null } : { decision });
      drop(id);   // decided: gone at once, whatever the refresh then does
      forget(id);
      setError(null);
      await load();
    } catch (e) {
      setError(e?.response?.data?.detail?.message || e?.response?.data?.detail || "Could not resolve.");
      // FF-01-R006 (R006-1c), the lead (24 Nov 2026): the decision's own answer feeds the read. A 401 is the sign-in
      // line at once; a 403 removes the rows and reads again; a 404 drops this row and reads again. Anything else
      // keeps the row with its error, and no read is started, except a change another review moved on (D4): its
      // values here are out of date, so they close and the list is read again.
      if (!hear(e, id) && e?.response?.data?.detail?.code === "sync_conflict_version_changed") {
        forget(id);
        load();
      }
    } finally { setBusy(null); }
  };

  const items = read.rows || [];
  if (read.status === "loading" || read.status === "refused" || (read.status === "answered" && items.length === 0)) return null;
  return (
    <section data-testid="sync-conflicts-card" className="mb-5 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-4">
      <div className="flex items-center justify-between mb-2">
        <div className="label-eyebrow">{title}</div>
        {items.length > 0 && <span className="text-sm text-equine-inkMuted" data-testid="sync-conflicts-count">{items.length}</span>}
      </div>
      {items.some((c) => !isChange(c)) && (
        <p className="text-sm text-equine-inkMuted mb-3">
          These field notes arrived while a matching record already existed. They were not saved twice; choose what to keep.
        </p>
      )}
      {items.some(isChange) && (
        <p className="text-sm text-equine-inkMuted mb-3" data-testid="sync-conflicts-change-intro">
          These daily check changes arrived after a newer edit to the same check. They were not applied; choose what to keep.
        </p>
      )}
      {read.status === "failed" && !read.rows && (
        <ReadProblem kind="failed" what="Held writes" testid="sync-conflicts" onRetry={load} retrying={read.retrying} />
      )}
      {read.status === "signedOut" && <SignInAgain testid="sync-conflicts" />}
      {error && read.status !== "signedOut" && <div role="alert" className="text-sm text-equine-clay mb-2">{error}</div>}
      <ul className="space-y-2">
        {items.map((c) => (
          <li key={c.id} data-testid={`sync-conflict-${c.id}`} className="rounded border border-equine-inkMuted/15 bg-equine-black/30 px-3 py-2">
            <div className="text-sm text-equine-ink">
              {kindLabel(c.kind)}{c.item_label ? ` · ${c.item_label}` : ""}
            </div>
            <div className="text-sm text-equine-inkMuted mt-0.5">
              {c.incoming_written_id ? "Written and flagged as a possible duplicate. " : "Held, not written. "}
              {c.differences?.length ? `Differs in: ${c.differences.join(", ")}.` : "No field differences."}
              {c.queued_at ? ` Queued ${fmtDateTime(c.queued_at)}.` : ""}
            </div>
            <button type="button" onClick={() => compare(c.id)} disabled={compared[c.id]?.status === "loading"}
                    aria-expanded={compared[c.id]?.status === "shown"} data-testid={`sync-conflict-compare-${c.id}`}
                    className="min-h-9 mt-2 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/25 px-3 py-1.5 rounded">
              {compared[c.id]?.status === "shown" ? "Hide Values" : "Compare Values"}
            </button>
            {compared[c.id]?.status === "failed" && (
              <div role="alert" className="text-sm text-equine-clay mt-1" data-testid={`sync-conflict-values-failed-${c.id}`}>
                These values could not be loaded. Choose Compare Values to try again.
              </div>
            )}
            {compared[c.id]?.status === "shown" && (
              <div className="mt-2" data-testid={`sync-conflict-values-${c.id}`}>
                <table className="w-full text-sm text-left">
                  <thead className="text-equine-inkMuted">
                    <tr><th scope="col" className="pr-3 font-normal">Field</th><th scope="col" className="pr-3 font-normal">On Record</th>
                      <th scope="col" className="font-normal">Held Change</th></tr>
                  </thead>
                  <tbody className="text-equine-ink">
                    {(compared[c.id].data.fields || []).map((f) => (
                      <tr key={f.field} data-testid={`sync-conflict-value-${c.id}-${f.field}`}>
                        <th scope="row" className="pr-3 font-normal align-top">{f.field}</th>
                        <td className="pr-3 align-top">{shown(f.current)}</td>
                        <td className="align-top">{shown(f.proposed)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="text-sm text-equine-inkMuted mt-1">
                  {heldLine(compared[c.id].data)}
                  {compared[c.id].data.record_at ? ` On record since ${fmtDateTime(compared[c.id].data.record_at)}.` : ""}
                </p>
                {compared[c.id].data.edited_since_hold && (
                  <p className="text-sm text-equine-clay mt-1" data-testid={`sync-conflict-edited-${c.id}`}>{EDITED_SINCE_HOLD}</p>
                )}
              </div>
            )}
            {canResolve ? (
              <div className="flex flex-wrap gap-2 mt-2">
                <button type="button" disabled={busy === c.id} onClick={() => resolve(c, "keep_existing")}
                        data-testid={`sync-conflict-keep-${c.id}`}
                        className="min-h-9 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/25 px-3 py-1.5 rounded">
                  {c.incoming_written_id ? "Noted, Keep Both" : "Keep Existing"}
                </button>
                {isChange(c) && !compared[c.id]?.data?.edited_since_hold && (
                  <button type="button" disabled={busy === c.id} onClick={() => resolve(c, "write_incoming")}
                          data-testid={`sync-conflict-apply-${c.id}`}
                          className="min-h-9 text-sm tracking-[0.06em] uppercase border border-equine-lilac/40 text-equine-ink px-3 py-1.5 rounded">
                    Apply This Change
                  </button>
                )}
                {!c.incoming_written_id && !isChange(c) && (
                  <button type="button" disabled={busy === c.id} onClick={() => resolve(c, "both_distinct")}
                          data-testid={`sync-conflict-both-${c.id}`}
                          className="min-h-9 text-sm tracking-[0.06em] uppercase border border-equine-lilac/40 text-equine-ink px-3 py-1.5 rounded">
                    Both Were Real, Save It
                  </button>
                )}
              </div>
            ) : (
              <div className="text-sm text-equine-inkMuted mt-1" data-testid={`sync-conflict-readonly-${c.id}`}>An admin or barn manager will review this.</div>
            )}
          </li>
        ))}
      </ul>
      <WidgetReadNote read={read} timezone={timezone} testid="sync-conflicts" onRetry={load} />
    </section>
  );
}
