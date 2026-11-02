import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, StatusPill } from "./Primitives";

// FF-22-R010 (FACILITY_FEATURES=staff_reviews), founder 1 and 2 Nov: employee performance
// reviews rated in words only (Exceeding expectations, Meeting expectations, Improvement
// needed, Does not apply), never numbers. A staff member's supervisor (or the barn owner or
// an admin) writes them; barn management sets who supervises whom. The person reviewed sees a
// shared review only when their supervisor makes it visible, and has no comment section. A
// shared review is never edited: a correction replaces it. Renders nothing when the switch is
// off or the person neither writes, receives nor assigns reviews.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const STATE = { draft: ["Draft", "neutral"], shared: ["Shared", "success"], superseded: ["Replaced", "warning"] };

function ReviewBody({ review, areas }) {
  return (
    <div className="text-[12.5px] text-equine-inkMuted leading-relaxed">
      <div>{review.period_start} to {review.period_end} · by {review.author_name}</div>
      <div className="text-equine-ink mt-1" data-testid={`staff-review-overall-${review.id}`}>Overall: {review.overall_label}</div>
      <ul className="mt-1">
        {areas.map((a) => <li key={a.key}>{a.label}: {review.area_labels?.[a.key]}</li>)}
      </ul>
      {review.comment && <div className="mt-1 whitespace-pre-wrap">{review.comment}</div>}
    </div>
  );
}

export default function StaffReviewsCard() {
  const { user } = useAuth() || {};
  const [caps, setCaps] = useState(null);
  const [mine, setMine] = useState([]);
  const [staff, setStaff] = useState([]);
  const [lines, setLines] = useState(null);
  const [subject, setSubject] = useState("");
  const [reviews, setReviews] = useState([]);
  const [truncated, setTruncated] = useState(false);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);

  const loadReviews = useCallback(async (who) => {
    try {
      const { data } = await api.get("/staff-reviews", { params: who ? { subject_user_id: who } : {} });
      if (live.current) { setReviews(data.reviews || []); setTruncated(Boolean(data.truncated)); }
    } catch { if (live.current) { setReviews([]); setTruncated(false); } }
  }, []);
  const load = useCallback(() => api.get("/staff-reviews/capabilities").then((r) => {
    if (!live.current) return;
    setCaps(r.data);
    if (!r.data?.enabled) return;
    if (r.data.can_read_own) {
      api.get("/staff-reviews/mine").then((m) => { if (live.current) setMine(m.data.reviews || []); }).catch(() => {});
    }
    if (r.data.can_set_supervisors) {
      api.get("/staff-reviews/supervisors").then((s) => { if (live.current) setLines(s.data); }).catch(() => {});
    }
    if (r.data.can_write) {
      api.get("/staff-reviews/staff").then((s) => { if (live.current) setStaff(s.data.staff || []); }).catch(() => {});
      loadReviews("");
    }
  }).catch(() => { if (live.current) setCaps(null); }), [loadReviews]);
  useEffect(() => { load(); }, [load]);
  if (!caps?.enabled || (!caps.can_write && !caps.can_read_own && !caps.can_set_supervisors)) return null;

  const overallChoices = caps.ratings.filter((r) => caps.overall_allows_does_not_apply || r.value !== "does_not_apply");
  const blank = (who, supersedes = null) => ({ subject_user_id: who, period_start: "", period_end: "", overall: "",
    areas: Object.fromEntries(caps.areas.map((a) => [a.key, ""])), comment: "", supersedes });
  const fromReview = (r) => ({ id: r.id, version: r.version, subject_user_id: r.subject_user_id, period_start: r.period_start,
    period_end: r.period_end, overall: r.overall, areas: { ...r.areas }, comment: r.comment || "", supersedes: r.supersedes });
  const pick = (who) => { setSubject(who); setForm(null); loadReviews(who); };
  const act = async (fn, done, after) => {
    if (busy) return;
    setBusy(true);
    try { await fn(); toast.success(done); setForm(null); await (after ? after() : loadReviews(subject)); }
    catch (err) { toast.error(refusal(err, "The change could not be saved.")); }
    finally { if (live.current) setBusy(false); }
  };
  const save = (e) => {
    e.preventDefault();
    const body = { period_start: form.period_start, period_end: form.period_end, overall: form.overall, areas: form.areas,
      comment: form.comment, supersedes: form.supersedes };
    act(() => (form.id ? api.put(`/staff-reviews/${form.id}`, { ...body, version: form.version })
      : api.post("/staff-reviews", { ...body, subject_user_id: form.subject_user_id })), "Draft saved.");
  };
  const share = (r) => act(() => api.post(`/staff-reviews/${r.id}/share`, { version: r.version }), "Review shared. Only supervisors see it until you make it visible.");
  const discard = (r) => act(() => api.post(`/staff-reviews/${r.id}/discard`, { version: r.version }), "Draft discarded.");
  const show = (r, visible) => act(() => api.post(`/staff-reviews/${r.id}/visibility`, { version: r.version, visible }),
    visible ? `${r.subject_name} can now see this review.` : `This review is hidden from ${r.subject_name}.`);
  const assign = (p, supervisor) => act(() => api.put(`/staff-reviews/supervisors/${p.user_id}`,
    { version: p.version, supervisor_user_id: supervisor || null }), "Supervisor saved.", load);
  const reviewable = new Set(staff.map((p) => p.user_id));

  return (
    <Card hover={false} className="mb-6" data-testid="staff-reviews">
      {caps.can_read_own && (
        <div className="mb-4" data-testid="staff-reviews-mine">
          <div className="label-eyebrow-muted mb-2">My performance reviews</div>
          {mine.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No reviews have been shared with you.</div>
            : mine.map((r) => (
              <div key={r.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 mb-2" data-testid={`staff-review-mine-${r.id}`}>
                <ReviewBody review={r} areas={caps.areas} />
              </div>
            ))}
        </div>
      )}
      {caps.can_set_supervisors && lines && (
        <div className="mb-4" data-testid="staff-reviews-supervisors">
          <div className="label-eyebrow-muted mb-2">Supervisors</div>
          <div className="text-[12px] text-equine-inkMuted mb-2">A staff member's supervisor writes their performance reviews. The barn owner and admins can review anyone.</div>
          {lines.staff.map((p) => (
            <label key={p.user_id} className="text-[12.5px] text-equine-ink flex flex-wrap items-center gap-2 mb-1">
              <span className="min-w-[10rem]">{p.name}</span>
              <select className="input" value={p.supervisor_user_id || ""} disabled={!p.can_change || busy}
                onChange={(e) => assign(p, e.target.value)} data-testid={`staff-review-supervisor-${p.user_id}`}>
                <option value="">No supervisor</option>
                {lines.supervisors.filter((s) => s.user_id !== p.user_id).map((s) => <option key={s.user_id} value={s.user_id}>{s.name}</option>)}
              </select>
            </label>
          ))}
        </div>
      )}
      {caps.can_write && (
        <div data-testid="staff-reviews-manage">
          <div className="label-eyebrow-muted mb-2">Performance reviews</div>
          <div className="flex flex-wrap gap-2 items-end mb-3">
            <label className="text-[12px] text-equine-inkMuted">Staff member
              <select className="input block" value={subject} onChange={(e) => pick(e.target.value)} data-testid="staff-review-subject">
                <option value="">Everyone I review</option>
                {staff.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}
              </select>
            </label>
            <button type="button" className="btn-secondary" disabled={!subject || busy} onClick={() => setForm(blank(subject))}
              data-testid="staff-review-new">Write a review</button>
          </div>
          {form && (
            <form onSubmit={save} className="rounded-lg border border-equine-hairline p-3 mb-3" data-testid="staff-review-form">
              {form.supersedes && <div className="text-[12px] text-equine-inkMuted mb-2">This review replaces a shared one once you share it.</div>}
              <div className="flex flex-wrap gap-2 items-end mb-2">
                <label className="text-[12px] text-equine-inkMuted">From
                  <input type="date" className="input block" required value={form.period_start}
                    onChange={(e) => setForm({ ...form, period_start: e.target.value })} data-testid="staff-review-start" />
                </label>
                <label className="text-[12px] text-equine-inkMuted">To
                  <input type="date" className="input block" required value={form.period_end}
                    onChange={(e) => setForm({ ...form, period_end: e.target.value })} data-testid="staff-review-end" />
                </label>
                <label className="text-[12px] text-equine-inkMuted">Overall
                  <select className="input block" required value={form.overall} onChange={(e) => setForm({ ...form, overall: e.target.value })}
                    data-testid="staff-review-overall">
                    <option value="">Choose…</option>
                    {overallChoices.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                  </select>
                </label>
              </div>
              <div className="flex flex-wrap gap-2 items-end mb-2">
                {caps.areas.map((a) => (
                  <label key={a.key} className="text-[12px] text-equine-inkMuted">{a.label}
                    <select className="input block" required value={form.areas[a.key]} data-testid={`staff-review-area-${a.key}`}
                      onChange={(e) => setForm({ ...form, areas: { ...form.areas, [a.key]: e.target.value } })}>
                      <option value="">Choose…</option>
                      {caps.ratings.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                    </select>
                  </label>
                ))}
              </div>
              {caps.comment && (
                <label className="text-[12px] text-equine-inkMuted block mb-2">Supervisor comment (optional)
                  <textarea className="input block w-full" rows={3} maxLength={caps.comment_max} value={form.comment}
                    onChange={(e) => setForm({ ...form, comment: e.target.value })} data-testid="staff-review-comment" />
                </label>
              )}
              <div className="flex gap-2">
                <button type="submit" className="btn-primary" disabled={busy} data-testid="staff-review-save">Save draft</button>
                <button type="button" className="btn-secondary" onClick={() => setForm(null)}>Cancel</button>
              </div>
            </form>
          )}
          {truncated && <div className="text-[12px] text-equine-inkMuted mb-2" data-testid="staff-reviews-truncated">
            Showing the most recent reviews only. Choose a staff member to see theirs.</div>}
          {reviews.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No reviews yet.</div> : reviews.map((r) => {
            const [label, tone] = STATE[r.state] || [r.state, "neutral"];
            const own = r.author_user_id === user?.id;
            const canAct = reviewable.has(r.subject_user_id);
            return (
              <div key={r.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 mb-2" data-testid={`staff-review-${r.id}`}>
                <div className="flex items-start justify-between gap-3 mb-1">
                  <div className="font-display text-lg text-equine-ink">{r.subject_name}</div>
                  <div className="flex gap-1">
                    <StatusPill tone={tone}>{label}</StatusPill>
                    {r.state === "shared" && <StatusPill tone={r.visible_to_employee ? "info" : "neutral"}>
                      {r.visible_to_employee ? `Visible to ${r.subject_name}` : `Hidden from ${r.subject_name}`}</StatusPill>}
                  </div>
                </div>
                <ReviewBody review={r} areas={caps.areas} />
                <div className="flex flex-wrap gap-2 mt-2">
                  {r.state === "draft" && own && canAct && <>
                    <button type="button" className="btn-secondary" disabled={busy} onClick={() => setForm(fromReview(r))}>Edit</button>
                    <button type="button" className="btn-primary" disabled={busy} onClick={() => share(r)} data-testid={`staff-review-share-${r.id}`}>Share</button>
                  </>}
                  {/* A draft about someone who has left can still be discarded. */}
                  {r.state === "draft" && own && <button type="button" className="btn-secondary" disabled={busy} onClick={() => discard(r)}
                    data-testid={`staff-review-discard-${r.id}`}>Discard</button>}
                  {r.state === "shared" && canAct && <>
                    {r.can_set_visibility && <button type="button" className="btn-secondary" disabled={busy} data-testid={`staff-review-visibility-${r.id}`}
                      onClick={() => show(r, !r.visible_to_employee)}>
                      {r.visible_to_employee ? `Hide from ${r.subject_name}` : `Make visible to ${r.subject_name}`}</button>}
                    {r.can_set_visibility && <button type="button" className="btn-secondary" disabled={busy} data-testid={`staff-review-replace-${r.id}`}
                      onClick={() => { setSubject(r.subject_user_id); setForm(blank(r.subject_user_id, r.id)); }}>Write a replacement</button>}
                  </>}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}
