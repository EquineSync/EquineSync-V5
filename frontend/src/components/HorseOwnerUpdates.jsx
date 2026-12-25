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
import { PublicationConfirm, answerLost, asReviewed, checkLostAnswer, loadPublication, publishedNotice } from "./OwnerUpdatePublication";

/**
 * Phase 7C-2 — staff composer for Owner Updates, scoped to one horse.
 *
 * Rendered on the HorseProfile "Updates" tab for {admin, barn_owner, barn_manager, trainer} (ROLE_GROUPS.ownerUpdates;
 * B12: a Barn Owner is barn management in the active barn for ordinary owner updates).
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
const without = (rows, id) => Object.fromEntries(Object.entries(rows).filter(([key]) => key !== id));

export default function HorseOwnerUpdates({ horseId }) {
  const { user } = useAuth();
  return <HorseOwnerUpdatesWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role, horseId])} horseId={horseId} user={user} />;
}
function HorseOwnerUpdatesWorkspace({ horseId, user }) {
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const [items, setItems] = useState(null);
  const [refreshFailed, setRefreshFailed] = useState(false);   // CodeRabbit r4866141600: the last reload failed
  const generation = useRef(0);
  const loads = useRef(0);   // #1888 review: only the latest list reload's answer is applied
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: () => { generation.current += 1; setItems([]); setBusyRows({}); setEditing({}); setConfirm({}); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const retained = useOwnerUpdateRecoveryContexts("owner_update_edit", horseId);
  const [busyRows, setBusyRows] = useState({});   // row id -> the request that row is waiting on
  const [editing, setEditing] = useState({});
  const [confirm, setConfirm] = useState({});   // FF-11-R005: row id -> the publication preview being confirmed
  // B12 review E: each row's busy state and confirmation are its own, and a request ends only what it started, so one
  // update's publication finishing never closes or frees a preview opened meanwhile for another update.
  const begin = (id) => { const request = {}; setBusyRows((rows) => ({ ...rows, [id]: request })); return request; };
  const end = (id, request) => setBusyRows((rows) => (rows[id] === request ? without(rows, id) : rows));
  const close = (id, shown) => setConfirm((open) => (!shown || open[id] === shown ? without(open, id) : open));
  // FF-38-R011 T3: an owner update drafted from this week's shared training, for trainers.
  const draftOffered = useSummaryOffered("owner-update", user?.role === "trainer");
  const [seed, setSeed] = useState(null);

  const load = useCallback(() => {
    const version = generation.current;
    const mine = ++loads.current;
    const latest = () => version === generation.current && mine === loads.current;
    return api
      .get(`/owner-updates?horse_id=${horseId}`, requestContext)
      .then((r) => { if (latest()) { setItems(Array.isArray(r.data) ? r.data : []); setRefreshFailed(false); } })
      // A reload that fails keeps the last list shown (a draft and its Publish stay), and says so with a retry.
      .catch(() => { if (latest()) setRefreshFailed(true); });
  }, [horseId, requestContext]);
  useEffect(() => { load(); }, [load]);

  // FF-11-R005: Publish shows the exact copy and who will read it first; confirming sends exactly that.
  const review = async (u) => {
    const version = generation.current;
    const request = begin(u.id);
    try {
      const shown = await loadPublication(api, u.id, requestContext);
      if (version !== generation.current) return;
      // B12 review D: a preview of another version than the row on screen (saved elsewhere since this list loaded) brings
      // the list up to date first. The confirmation shows only while the row and the copy are the same version.
      if (shown.reviewed_version !== u.updated_at) await load();
      if (version === generation.current) setConfirm((open) => ({ ...open, [u.id]: shown }));
    } catch (err) {
      if (version !== generation.current) return;
      // #1888 item 6: a refused preview (archived, published or moved since this list loaded, or no longer this
      // person's to publish) brings the list up to date, so the row shows what the server has now.
      if (err?.response && err.response.status < 500) load();
      toast.error(err?.response?.data?.detail || "Could not show what the owner will read.");
    } finally {
      if (version === generation.current) end(u.id, request);
    }
  };
  const publish = async (id) => {
    const version = generation.current;
    const shown = confirm[id];
    if (!shown) return;
    const request = begin(id);
    try {
      const { data } = await api.post(`/owner-updates/${id}/publish`, asReviewed(shown), requestContext);
      if (version !== generation.current) return;
      toast.success(publishedNotice(shown, "publish", data));
      close(id, shown);
      load();
    } catch (err) {
      if (version !== generation.current) return;
      if (answerLost(err)) {   // #1888 item 6: the result is not known; the update says what happened
        const checked = await checkLostAnswer(api, id, requestContext, "publish");
        if (version !== generation.current) return;
        if (checked.published) { toast.success(checked.message); close(id, shown); load(); }
        else toast.error(checked.message);   // still open: confirming again sends the same request
        return;
      }
      if (err?.response?.status === 409) {   // changed since the preview: reload it, to be reviewed again
        close(id, shown);
        load();
      }
      toast.error(err?.response?.data?.detail || "Could not publish this update.");
    } finally {
      if (version === generation.current) end(id, request);
    }
  };

  const act = async (id, verb, label) => {
    const version = generation.current;
    const request = begin(id);
    try {
      await api.post(`/owner-updates/${id}/${verb}`, undefined, requestContext);
      if (version !== generation.current) return;
      toast.success(label);
      window.dispatchEvent(new Event("owner-updates-changed"));   // CodeRabbit r4866141616: the menu's badge
      load();
    } catch (err) {
      if (version !== generation.current) return;
      const detail = err?.response?.data?.detail;
      toast.error(detail || "Action failed.");
    } finally {
      if (version === generation.current) end(id, request);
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
            <h3 className="font-display text-xl text-equine-ivory">New Owner Update</h3>
            <div className="text-sm text-equine-inkMuted">
              A note for this horse&apos;s owner. Drafts stay private until published.
            </div>
          </div>
        </div>
        {draftOffered && (
          <div className="mb-4">
            <CitedSummary kind="owner-update" subject={horseId} prepareLabel="Draft From This Week's Shared Training"
              useLabel="Use as the Update Text" onUse={(body) => setSeed({ body, at: Date.now() })} />
          </div>
        )}
        <OwnerUpdateEditor horseId={horseId} seed={seed} onSuccess={() => { setSeed(null); toast.success("Draft saved."); load(); }} />
      </Card>

      {retained.error && <p role="alert" className="text-sm mb-3">{retained.error}</p>}
      {retained.items.map(u => <Card key={`retained:${u.id}:${u.updated_at}`} className="mb-3"><h3>Unfinished Update Confirmation</h3><OwnerUpdateEditor horseId={horseId} update={u} openInitially onSuccess={() => { retained.remove(u.id); load(); }} /></Card>)}
      {/* ───── List ───── */}
      {refreshFailed && (
        <div role="alert" className="mb-3 text-sm text-equine-ink" data-testid="owner-updates-refresh-failed">
          {items === null ? "Could not load the updates." : "Could not refresh the updates. Showing the last loaded list; it may be out of date."}{" "}
          <button type="button" onClick={load} className="underline" data-testid="owner-updates-refresh-retry">Retry</button>
        </div>
      )}
      {items === null && !refreshFailed && (
        <div className="py-8 text-center text-equine-inkMuted text-sm">Loading updates…</div>
      )}
      {items !== null && items.length === 0 && (
        <div className="py-8 text-center text-equine-inkMuted text-sm" data-testid="updates-empty">
          No updates yet for this horse.
        </div>
      )}
      {items !== null && items.length > 0 && (
        <div className="space-y-3">
          {items.map((u) => {
            const busy = Boolean(busyRows[u.id]);
            return (
              <Card key={u.id} hover={false} data-testid={`owner-update-row-${u.id}`}>
                <div className="flex items-center gap-2 mb-2 flex-wrap">
                  <StatusPill tone={STATUS_TONE[u.status] || "neutral"}>
                    {u.status === "pending_review" ? "awaiting review" : u.status}
                  </StatusPill>
                  <span className="text-sm uppercase tracking-[0.06em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted capitalize">{u.kind}</span>
                  <span className="text-sm uppercase tracking-[0.06em] px-2 py-0.5 rounded-full bg-equine-soft border border-equine-steel/30 text-equine-inkMuted">{u.visibility.replace("_", " ")}</span>
                  {u.sensitive && <span className="text-sm uppercase tracking-[0.06em] text-equine-ink">sensitive</span>}
                  <span className="ml-auto text-sm text-equine-inkMuted">{fmtDate(u.created_at)}</span>
                </div>

                <p className="text-[15px] leading-relaxed whitespace-pre-line">{u.body}</p>
                {/* FF-11-R005: the note a reviewer left when sending this update back, for whoever edits the draft. */}
                {u.status === "draft" && u.review_note && (
                  <div className="mt-3 rounded-lg bg-equine-soft border border-equine-steel/30 px-3 py-2 text-sm text-equine-ink"
                    data-testid={`owner-update-review-note-${u.id}`}>
                    <p className="font-medium">Changes Requested</p>
                    <p className="whitespace-pre-line break-words">{u.review_note}</p>
                  </div>
                )}
                {u.status === "draft" && !retained.items.some(old => old.id === u.id) && <OwnerUpdateEditor key={`${u.id}:${u.updated_at}`} horseId={horseId} update={u} onOpenChange={open => setEditing(old => ({ ...old, [u.id]: open }))} onSuccess={load} />}

                {u.status === "draft" && !editing[u.id] && !retained.items.some(old => old.id === u.id) && (
                  <div className="flex gap-2 mt-3 flex-wrap">
                    <RowBtn testid={`update-submit-${u.id}`} onClick={() => act(u.id, "submit", "Submitted for review.")} icon={Send} label="Submit for Review" busy={busy} />
                    {/* #1888 item 4: offered only where the server says this person may publish it. */}
                    {!u.sensitive && u.may_publish && (
                      <RowBtn testid={`update-publish-${u.id}`} onClick={() => review(u)} icon={Upload} label="Publish" busy={busy} primary />
                    )}
                  </div>
                )}
                {confirm[u.id] && u.status === "draft" && confirm[u.id].reviewed_version === u.updated_at && (
                  <PublicationConfirm shown={confirm[u.id]} verb="publish" busy={busy} onConfirm={() => publish(u.id)}
                    onCancel={() => close(u.id)} testid={`update-publish-confirm-${u.id}`} />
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
    className={`inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm rounded-lg transition-colors disabled:opacity-50 ${
      primary
        ? "btn-primary"
        : "border border-equine-steel/40 text-equine-inkMuted hover:text-equine-ivory hover:border-equine-lilac"
    }`}
  >
    {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Icon className="w-3.5 h-3.5" />} {label}
  </button>
);
