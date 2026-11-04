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

const REVIEW_ROLES = ["admin", "barn_manager", "trainer"];

/**
 * Phase 7C-3 — Manager Review Queue.
 *
 * Reviewers ({admin, barn_manager, trainer}) clear `pending_review` Owner Updates:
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
  const generation = useRef(0);
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: () => { generation.current += 1; setItems([]); setHorses([]); setBusyId(null); setNoteFor(null); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const retained = useOwnerUpdateRecoveryContexts("owner_update_review");
  const [horses, setHorses] = useState([]);
  const [busyId, setBusyId] = useState(null);
  const [noteFor, setNoteFor] = useState(null);

  const load = useCallback(() => {
    const version = generation.current;
    api
      .get("/owner-updates?status=pending_review", requestContext)
      .then((r) => { if (version === generation.current) setItems(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (version === generation.current) setItems([]); });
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
  const ping = () => window.dispatchEvent(new Event("owner-updates-changed"));

  const approve = async (u) => {
    const version = generation.current;
    setBusyId(u.id);
    try {
      await api.post(`/owner-updates/${u.id}/approve`, undefined, requestContext);
      if (version !== generation.current) return;
      toast.success("Approved & published to the owner.");
      ping();
      load();
    } catch (e) {
      if (version !== generation.current) return;
      toast.error(e?.response?.data?.detail || "Could not approve this update.");
    } finally {
      if (version === generation.current) setBusyId(null);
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
      {items === null && (
        <div className="py-12 text-center text-equine-platinum/50 text-[13px]">Loading the queue…</div>
      )}

      {items !== null && items.length === 0 && (
        <Card className="text-center py-12" data-testid="review-empty">
          <ClipboardCheck className="w-7 h-7 text-equine-lilac/70 mx-auto mb-3" strokeWidth={1.5} />
          <div className="text-[14px] text-equine-ivory">Nothing is waiting for review.</div>
          <div className="text-[12px] text-equine-platinum/50 mt-1">Submitted updates will appear here for approval.</div>
        </Card>
      )}

      {items !== null && items.length > 0 && (
        <div className="space-y-3">
          {items.map((u) => {
            const busy = busyId === u.id;
            const blocked = u.sensitive && u.author_user_id === user.id;
            return (
              <Card key={u.id} hover={false} data-testid={`review-row-${u.id}`}>
                <div className="flex items-center gap-2 mb-2 flex-wrap">
                  <StatusPill tone="warning">awaiting review</StatusPill>
                  <span className="text-[12.5px] text-equine-ivory font-medium">{horseName(u.horse_id)}</span>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-platinum/70 capitalize">{u.kind}</span>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-platinum/70">{u.visibility.replace("_", " ")}</span>
                  {u.sensitive && <span className="text-[10px] uppercase tracking-[0.18em] text-equine-lilac/80">sensitive</span>}
                  <span className="ml-auto text-[11px] text-equine-platinum/40">{fmtDate(u.created_at)}</span>
                </div>

                <p className="text-[13.5px] text-equine-silver/85 leading-relaxed whitespace-pre-line mb-3">{u.body}</p>

                {blocked && (
                  <div className="flex items-center gap-2 mb-3 text-[12px] text-equine-lilac/90" data-testid={`review-approve-blocked-${u.id}`}>
                    <ShieldAlert className="w-3.5 h-3.5" /> You authored this — another reviewer must approve.
                  </div>
                )}

                <div className="flex gap-2 flex-wrap">
                  <button
                    data-testid={`review-approve-${u.id}`}
                    onClick={() => approve(u)}
                    disabled={busy || blocked}
                    className="inline-flex items-center gap-1.5 btn-primary !py-1.5 !px-3 text-[12.5px] disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />} Approve
                  </button>
                  <ReviewNoteEditor key={`${u.id}:${u.updated_at}`} update={u} open={noteFor === u.id} onOpen={() => setNoteFor(u.id)} onClose={() => setNoteFor(null)} onSuccess={() => { ping(); load(); }} />
                </div>
              </Card>
            );
          })}
        </div>
      )}

    </div>
  );
}
