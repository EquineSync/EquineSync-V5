import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { api, fmtDate, activeBarn } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { Megaphone, Send, Upload, Archive, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import useOwnerUpdateRecoveryContexts from "../hooks/useOwnerUpdateRecoveryContexts";
import { OwnerUpdateEditor } from "./OwnerUpdateEditors";
import CitedSummary, { useSummaryOffered } from "./CitedSummary";
import { PublicationConfirm, asReviewed, loadPublication } from "./OwnerUpdatePublication";

/**
 * Phase 7C-2 — staff composer for Owner Updates, scoped to one horse.
 *
 * Rendered on the HorseProfile "Updates" tab for {admin, barn_manager, trainer}.
 * Drives the author lifecycle only: create draft -> edit -> publish (non-sensitive)
 * / submit (sensitive) -> archive. Review actions (approve / request-changes) are
 * intentionally NOT here — those belong to 7C-3 (manager review queue).
 */
const STATUS_TONE = {
  draft: "neutral",
  pending_review: "warning",
  published: "success",
  archived: "neutral",
};

export default function HorseOwnerUpdates({ horseId }) {
  const { user } = useAuth();
  return <HorseOwnerUpdatesWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role, horseId])} horseId={horseId} user={user} />;
}
function HorseOwnerUpdatesWorkspace({ horseId, user }) {
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const [items, setItems] = useState(null);
  const generation = useRef(0);
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: () => { generation.current += 1; setItems([]); setBusyId(null); setEditing({}); setConfirm(null); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const retained = useOwnerUpdateRecoveryContexts("owner_update_edit", horseId);
  const [busyId, setBusyId] = useState(null);
  const [editing, setEditing] = useState({});
  const [confirm, setConfirm] = useState(null);   // FF-11-R005: the publication preview being confirmed
  // FF-38-R011 T3: an owner update drafted from this week's shared training, for trainers.
  const draftOffered = useSummaryOffered("owner-update", user?.role === "trainer");
  const [seed, setSeed] = useState(null);

  const load = useCallback(() => {
    const version = generation.current;
    api
      .get(`/owner-updates?horse_id=${horseId}`, requestContext)
      .then((r) => { if (version === generation.current) setItems(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (version === generation.current) setItems([]); });
  }, [horseId, requestContext]);
  useEffect(load, [load]);

  // FF-11-R005: Publish shows the exact copy and who will read it first; confirming sends exactly that.
  const review = async (id) => {
    const version = generation.current;
    setBusyId(id);
    try {
      const shown = await loadPublication(api, id, requestContext);
      if (version === generation.current) setConfirm({ id, shown });
    } catch (err) {
      if (version !== generation.current) return;
      toast.error(err?.response?.data?.detail || "Could not show what the owner will read.");
    } finally {
      if (version === generation.current) setBusyId(null);
    }
  };
  const publish = async () => {
    const version = generation.current;
    const { id, shown } = confirm;
    setBusyId(id);
    try {
      await api.post(`/owner-updates/${id}/publish`, asReviewed(shown), requestContext);
      if (version !== generation.current) return;
      toast.success("Published to the owner.");
      setConfirm(null);
      load();
    } catch (err) {
      if (version !== generation.current) return;
      if (err?.response?.status === 409) {   // changed since the preview: reload it, to be reviewed again
        setConfirm(null);
        load();
      }
      toast.error(err?.response?.data?.detail || "Action failed.");
    } finally {
      if (version === generation.current) setBusyId(null);
    }
  };

  const act = async (id, verb, label) => {
    const version = generation.current;
    setBusyId(id);
    try {
      await api.post(`/owner-updates/${id}/${verb}`, undefined, requestContext);
      if (version !== generation.current) return;
      toast.success(label);
      load();
    } catch (err) {
      if (version !== generation.current) return;
      const detail = err?.response?.data?.detail;
      toast.error(detail || "Action failed.");
    } finally {
      if (version === generation.current) setBusyId(null);
    }
  };

  return (
    <div data-testid="horse-owner-updates">
      {/* ───── Composer ───── */}
      <Card className="mb-6" data-testid="updates-composer">
        <div className="flex items-center gap-3 mb-4">
          <div className="w-9 h-9 rounded-lg bg-equine-soft flex items-center justify-center">
            <Megaphone strokeWidth={1.5} className="w-4 h-4 text-equine-lilac" />
          </div>
          <div>
            <h3 className="font-display text-xl text-equine-ivory">New owner update</h3>
            <div className="text-[12px] text-equine-inkMuted">
              A note for this horse&apos;s owner. Drafts stay private until published.
            </div>
          </div>
        </div>
        {draftOffered && (
          <div className="mb-4">
            <CitedSummary kind="owner-update" subject={horseId} prepareLabel="Draft from this week's shared training"
              useLabel="Use as the update text" onUse={(body) => setSeed({ body, at: Date.now() })} />
          </div>
        )}
        <OwnerUpdateEditor horseId={horseId} seed={seed} onSuccess={() => { setSeed(null); toast.success("Draft saved."); load(); }} />
      </Card>

      {retained.error && <p role="alert" className="text-sm mb-3">{retained.error}</p>}
      {retained.items.map(u => <Card key={`retained:${u.id}:${u.updated_at}`} className="mb-3"><h3>Unfinished update confirmation</h3><OwnerUpdateEditor horseId={horseId} update={u} openInitially onSuccess={() => { retained.remove(u.id); load(); }} /></Card>)}
      {/* ───── List ───── */}
      {items === null && (
        <div className="py-8 text-center text-equine-inkMuted text-[13px]">Loading updates…</div>
      )}
      {items !== null && items.length === 0 && (
        <div className="py-8 text-center text-equine-inkMuted text-[13px]" data-testid="updates-empty">
          No updates yet for this horse.
        </div>
      )}
      {items !== null && items.length > 0 && (
        <div className="space-y-3">
          {items.map((u) => {
            const busy = busyId === u.id;
            return (
              <Card key={u.id} hover={false} data-testid={`owner-update-row-${u.id}`}>
                <div className="flex items-center gap-2 mb-2 flex-wrap">
                  <StatusPill tone={STATUS_TONE[u.status] || "neutral"}>
                    {u.status === "pending_review" ? "awaiting review" : u.status}
                  </StatusPill>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted capitalize">{u.kind}</span>
                  <span className="text-[10px] uppercase tracking-[0.18em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted">{u.visibility.replace("_", " ")}</span>
                  {u.sensitive && <span className="text-[10px] uppercase tracking-[0.18em] text-equine-lilac/80">sensitive</span>}
                  <span className="ml-auto text-[11px] text-equine-inkMuted">{fmtDate(u.created_at)}</span>
                </div>

                <p className="text-[13.5px] leading-relaxed whitespace-pre-line">{u.body}</p>
                {u.status === "draft" && !retained.items.some(old => old.id === u.id) && <OwnerUpdateEditor key={`${u.id}:${u.updated_at}`} horseId={horseId} update={u} onOpenChange={open => setEditing(old => ({ ...old, [u.id]: open }))} onSuccess={load} />}

                {u.status === "draft" && !editing[u.id] && !retained.items.some(old => old.id === u.id) && (
                  <div className="flex gap-2 mt-3 flex-wrap">
                    <RowBtn testid={`update-submit-${u.id}`} onClick={() => act(u.id, "submit", "Submitted for review.")} icon={Send} label="Submit for review" busy={busy} />
                    {!u.sensitive && (
                      <RowBtn testid={`update-publish-${u.id}`} onClick={() => review(u.id)} icon={Upload} label="Publish" busy={busy} primary />
                    )}
                  </div>
                )}
                {confirm?.id === u.id && u.status === "draft" && confirm.shown.reviewed_version === u.updated_at && (
                  <PublicationConfirm shown={confirm.shown} verb="publish" busy={busy} onConfirm={publish}
                    onCancel={() => setConfirm(null)} testid={`update-publish-confirm-${u.id}`} />
                )}
                {u.status === "published" && (
                  <div className="flex gap-2 mt-3">
                    <RowBtn testid={`update-archive-${u.id}`} onClick={() => act(u.id, "archive", "Update archived.")} icon={Archive} label="Archive" busy={busy} />
                  </div>
                )}
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}

const RowBtn = ({ testid, onClick, icon: Icon, label, busy, primary }) => (
  <button
    data-testid={testid}
    onClick={onClick}
    disabled={busy}
    className={`inline-flex items-center gap-1.5 !py-1.5 !px-3 text-[12.5px] rounded-lg transition-colors disabled:opacity-50 ${
      primary
        ? "btn-primary"
        : "border border-equine-steel/40 text-equine-inkMuted hover:text-equine-ivory hover:border-equine-lilac"
    }`}
  >
    {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Icon className="w-3.5 h-3.5" />} {label}
  </button>
);
