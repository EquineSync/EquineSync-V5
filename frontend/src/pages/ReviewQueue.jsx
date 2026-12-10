import React, { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { Navigate } from "react-router-dom";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { api, fmtDate, activeBarn } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import { useAuth } from "../context/AuthContext";
import { PageHeader, Card, StatusPill } from "../components/Primitives";
import { Check, Loader2, ShieldAlert, ClipboardCheck } from "lucide-react";
import { toast } from "sonner";
import useOwnerUpdateRecoveryContexts from "../hooks/useOwnerUpdateRecoveryContexts";
import { ReviewNoteEditor } from "../components/OwnerUpdateEditors";
import { PublicationConfirm, answerLost, asReviewed, checkLostAnswer, loadPublication, publishedNotice } from "../components/OwnerUpdatePublication";
import { ROLE_GROUPS } from "../lib/permissions";

const REVIEW_ROLES = ROLE_GROUPS.ownerUpdates;
const without = (rows, id) => Object.fromEntries(Object.entries(rows).filter(([key]) => key !== id));

/**
 * Phase 7C-3 — Manager Review Queue.
 *
 * Reviewers ({admin, barn_owner, barn_manager, trainer}; B12: a Barn Owner is barn management in the active barn for
 * ordinary owner updates) clear `pending_review` Owner Updates:
 * Approve (-> published) or Request changes (-> draft, optional note). Four-eyes is
 * enforced in the UI (and by the backend): a reviewer cannot approve a SENSITIVE
 * update they authored. After each action a `owner-updates-changed` window event
 * refreshes the sidebar pending badge instantly. No backend changes.
 */
export default function ReviewQueue() {
  const { user } = useAuth();
  return <ReviewQueueWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role])} user={user} />;
}
function ReviewQueueWorkspace({ user }) {
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const canReview = REVIEW_ROLES.includes(user?.role);

  const [items, setItems] = useState(null);
  const [refreshFailed, setRefreshFailed] = useState(false);   // CodeRabbit r4866141600: the last reload failed
  const generation = useRef(0);
  const loads = useRef(0);   // #1888 review: only the latest list reload's answer is applied
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: () => { generation.current += 1; setItems([]); setHorses([]); setBusyRows({}); setNoteFor(null); setConfirm({}); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const retained = useOwnerUpdateRecoveryContexts("owner_update_review");
  const [horses, setHorses] = useState([]);
  const [busyRows, setBusyRows] = useState({});   // row id -> the request that row is waiting on
  const [noteFor, setNoteFor] = useState(null);
  const [confirm, setConfirm] = useState({});   // FF-11-R005: row id -> the publication preview being confirmed
  // B12 review E: each row's busy state and confirmation are its own, and a request ends only what it started, so one
  // update's approval finishing never closes or frees a preview opened meanwhile for another update.
  const begin = (id) => { const request = {}; setBusyRows((rows) => ({ ...rows, [id]: request })); return request; };
  const end = (id, request) => setBusyRows((rows) => (rows[id] === request ? without(rows, id) : rows));
  const close = (id, shown) => setConfirm((open) => (!shown || open[id] === shown ? without(open, id) : open));

  const load = useCallback(() => {
    const version = generation.current;
    const mine = ++loads.current;
    const latest = () => version === generation.current && mine === loads.current;
    return api
      .get("/owner-updates?status=pending_review", requestContext)
      .then((r) => { if (latest()) { setItems(Array.isArray(r.data) ? r.data : []); setRefreshFailed(false); } })
      // A reload that fails keeps the last queue shown, and says so with a retry.
      .catch(() => { if (latest()) setRefreshFailed(true); });
  }, [requestContext]);

  useEffect(() => {
    if (!canReview) return;
    load();
    const version = generation.current;
    api.get("/horses", withMergedHorses(requestContext)).then((r) => { if (version === generation.current) setHorses(r.data || []); }).catch(() => {});
    const onChange = () => load();
    window.addEventListener("owner-updates-changed", onChange);
    return () => window.removeEventListener("owner-updates-changed", onChange);
  }, [canReview, load, requestContext]);

  if (!canReview) return <Navigate to="/" replace />;

  const horseName = (id) => horses.find((h) => h.id === id)?.name || "Horse";
  // #1888 item 4: the queue lists only the updates the server says this person may approve.
  // #1888 item 4: Approve follows the server's per-row may_publish. Sending an update back needs only the review
  // capability, so every row stays listed with Request changes (the review of this successor, finding 6).
  const rows = items;
  const ping = () => window.dispatchEvent(new Event("owner-updates-changed"));

  // FF-11-R005: Approve shows the exact copy and who will read it first; confirming publishes exactly that.
  const approve = async (u) => {
    const version = generation.current;
    const request = begin(u.id);
    try {
      const shown = await loadPublication(api, u.id, requestContext);
      if (version !== generation.current) return;
      // B12 review D: a preview of another version than the row on screen (sent back, edited and resubmitted elsewhere
      // since this queue loaded) brings the queue up to date first. The confirmation shows only while the row and the
      // copy are the same version.
      if (shown.reviewed_version !== u.updated_at) await load();
      if (version === generation.current) setConfirm((open) => ({ ...open, [u.id]: shown }));
    } catch (e) {
      if (version !== generation.current) return;
      // #1888 item 6: a refused preview (approved, sent back or moved since this queue loaded, or no longer this
      // person's to approve) brings the queue up to date.
      if (e?.response && e.response.status < 500) load();
      toast.error(e?.response?.data?.detail || "Could not show what the owner will read.");
    } finally {
      if (version === generation.current) end(u.id, request);
    }
  };
  const confirmApproval = async (id) => {
    const version = generation.current;
    const shown = confirm[id];
    if (!shown) return;
    const request = begin(id);
    try {
      const { data } = await api.post(`/owner-updates/${id}/approve`, asReviewed(shown), requestContext);
      if (version !== generation.current) return;
      toast.success(publishedNotice(shown, "approve", data));
      close(id, shown);
      ping();
      load();
    } catch (e) {
      if (version !== generation.current) return;
      if (answerLost(e)) {   // #1888 item 6: the result is not known; the update says what happened
        const checked = await checkLostAnswer(api, id, requestContext, "approve");
        if (version !== generation.current) return;
        if (checked.published) { toast.success(checked.message); close(id, shown); ping(); load(); }
        else toast.error(checked.message);   // still open: confirming again sends the same request
        return;
      }
      if (e?.response?.status === 409) {   // changed since the preview: reload it, to be reviewed again
        close(id, shown);
        load();
      }
      toast.error(e?.response?.data?.detail || "Could not approve this update.");
    } finally {
      if (version === generation.current) end(id, request);
    }
  };

  return (
    <div data-testid="review-queue">
      <PageHeader
        eyebrow="Owner Trust"
        title="Review Queue"
        subtitle="Sensitive and submitted owner updates waiting for a reviewer."
      />

      {retained.error && <p role="alert" className="text-sm mb-3">{retained.error}</p>}
      {retained.items.map(u => <Card key={`retained:${u.id}:${u.updated_at}`} className="mb-3"><h3>Unfinished review confirmation</h3><ReviewNoteEditor update={u} open={noteFor === u.id} onOpen={() => setNoteFor(u.id)} onClose={() => setNoteFor(null)} onSuccess={() => { retained.remove(u.id); ping(); load(); }} /></Card>)}
      {refreshFailed && (
        <div role="alert" className="mb-3 text-[13px] text-equine-ink" data-testid="owner-updates-refresh-failed">
          {items === null ? "Could not load the queue." : "Could not refresh the queue. Showing the last loaded queue; it may be out of date."}{" "}
          <button type="button" onClick={load} className="underline" data-testid="owner-updates-refresh-retry">Retry</button>
        </div>
      )}
      {items === null && !refreshFailed && (
        <div className="py-12 text-center text-equine-inkMuted text-[13px]">Loading the queue…</div>
      )}

      {rows !== null && rows.length === 0 && (
        <Card className="text-center py-12" data-testid="review-empty">
          <ClipboardCheck className="w-7 h-7 text-equine-lilac/70 mx-auto mb-3" strokeWidth={1.5} />
          <div className="text-[14px] text-equine-ivory">Nothing is waiting for review.</div>
          <div className="text-[12px] text-equine-inkMuted mt-1">Submitted updates will appear here for approval.</div>
        </Card>
      )}

      {rows !== null && rows.length > 0 && (
        <div className="space-y-3">
          {rows.map((u) => {
            const busy = Boolean(busyRows[u.id]);
            const blocked = u.sensitive && u.author_user_id === user.id;
            return (
              <Card key={u.id} hover={false} data-testid={`review-row-${u.id}`}>
                <div className="flex items-center gap-2 mb-2 flex-wrap">
                  <StatusPill tone="warning">awaiting review</StatusPill>
                  <span className="text-[12.5px] text-equine-ivory font-medium">{horseName(u.horse_id)}</span>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted capitalize">{u.kind}</span>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted">{u.visibility.replace("_", " ")}</span>
                  {u.sensitive && <span className="text-[10px] uppercase tracking-[0.18em] text-equine-ink">sensitive</span>}
                  <span className="ml-auto text-[11px] text-equine-inkMuted">{fmtDate(u.created_at)}</span>
                </div>

                <p className="text-[13.5px] text-equine-ink leading-relaxed whitespace-pre-line mb-3">{u.body}</p>

                {blocked && (
                  <div className="flex items-center gap-2 mb-3 text-[12px] text-equine-clay" data-testid={`review-approve-blocked-${u.id}`}>
                    <ShieldAlert className="w-3.5 h-3.5" /> You authored this — another reviewer must approve.
                  </div>
                )}

                {u.may_publish !== true && (
                  <div className="mb-3 text-[12px] text-equine-inkMuted" data-testid={`review-approve-refused-${u.id}`}>
                    Only the horse's own trainers and barn management approve this update.
                  </div>
                )}

                <div className="flex gap-2 flex-wrap">
                  {u.may_publish === true && (
                    <button
                      data-testid={`review-approve-${u.id}`}
                      onClick={() => approve(u)}
                      disabled={busy || blocked}
                      className="inline-flex items-center gap-1.5 btn-primary !py-1.5 !px-3 text-[12.5px] disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />} Approve
                    </button>
                  )}
                  <ReviewNoteEditor key={`${u.id}:${u.updated_at}`} update={u} open={noteFor === u.id} onOpen={() => setNoteFor(u.id)} onClose={() => setNoteFor(null)} onSuccess={() => { ping(); load(); }} />
                </div>
                {confirm[u.id] && confirm[u.id].reviewed_version === u.updated_at && (
                  <PublicationConfirm shown={confirm[u.id]} verb="approve" busy={busy} onConfirm={() => confirmApproval(u.id)}
                    onCancel={() => close(u.id)} testid={`review-approve-confirm-${u.id}`} />
                )}
              </Card>
            );
          })}
        </div>
      )}

    </div>
  );
}
