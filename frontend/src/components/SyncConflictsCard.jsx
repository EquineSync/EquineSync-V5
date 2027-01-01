// WS-D4 (FD-2026-09-20-06): queued field writes the server held on arrival
// because a matching record already existed. Nothing was duplicated; a staff
// member decides. Barn management (admin, barn owner, barn manager) resolves; other staff see the list.
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a failed read says so with Try again, never "nothing held"; a refused
// one shows nothing; a failed refresh after a decision keeps the rows, with the time they are from; each read says when
// it was made, on the barn's clock (`timezone`, from Today's own read).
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

export default function SyncConflictsCard({ horseId = null, title = "Held for Review", timezone }) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);   // a decision that could not be saved
  const canResolve = RESOLVER_ROLES.has(String(user?.role || "").toLowerCase());
  const config = useMemo(() => ({ params: horseId ? { status: "open", horse_id: horseId } : { status: "open" } }), [horseId]);
  const [read, load, drop, hear] = useWidgetRead("/sync-conflicts", pick, config);

  const resolve = async (id, decision) => {
    setBusy(id);
    try {
      await api.post(`/sync-conflicts/${id}/resolve`, { decision });
      drop(id);   // decided: gone at once, whatever the refresh then does
      setError(null);
      await load();
    } catch (e) {
      setError(e?.response?.data?.detail?.message || e?.response?.data?.detail || "Could not resolve.");
      // FF-01-R006 (R006-1c), the lead (24 Nov 2026): the decision's own answer feeds the read. A 401 is the sign-in
      // line at once; a 403 removes the rows and reads again; a 404 drops this row and reads again. Anything else
      // keeps the row with its error, and no read is started.
      hear(e, id);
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
            {canResolve ? (
              <div className="flex flex-wrap gap-2 mt-2">
                <button type="button" disabled={busy === c.id} onClick={() => resolve(c.id, "keep_existing")}
                        data-testid={`sync-conflict-keep-${c.id}`}
                        className="min-h-9 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/25 px-3 py-1.5 rounded">
                  {c.incoming_written_id ? "Noted, Keep Both" : "Keep Existing"}
                </button>
                {isChange(c) && (
                  <button type="button" disabled={busy === c.id} onClick={() => resolve(c.id, "write_incoming")}
                          data-testid={`sync-conflict-apply-${c.id}`}
                          className="min-h-9 text-sm tracking-[0.06em] uppercase border border-equine-lilac/40 text-equine-ink px-3 py-1.5 rounded">
                    Apply This Change
                  </button>
                )}
                {!c.incoming_written_id && !isChange(c) && (
                  <button type="button" disabled={busy === c.id} onClick={() => resolve(c.id, "both_distinct")}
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
