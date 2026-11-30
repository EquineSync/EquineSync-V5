import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useWidgetRead, { isRecord, isRow } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";
import { Card, StatusPill } from "./Primitives";

// FF-22-R010 (FACILITY_FEATURES=staff_reviews), founder 1 and 2 Nov: employee performance
// reviews rated in words only (Exceeding expectations, Meeting expectations, Improvement
// needed, Does not apply), never numbers. A staff member's supervisor (or the barn owner or
// an admin) writes them; barn management sets who supervises whom. The person reviewed sees a
// shared review only when their supervisor makes it visible, and has no comment section. A
// shared review is never edited: a correction replaces it. Renders nothing when the switch is
// off or the person neither writes, receives nor assigns reviews.
// FF-01-R006 (R006-1c-5). The lead's ruling on 1c-5's reach (29 Nov 2026): "choice A. Change the three components, so
// every surface that renders them gets the same states". The lead's ruling 1 (29 Nov 2026): "The capabilities read
// answers whether the reviews card belongs to this person at all. Until it answers yes, the screen has promised
// nothing" ... "Once capabilities have answered and the card shows, say each part's failure." ... "A failed refresh
// keeps what was shown, marked." ... "Add no retry in this PR: a remount reads again, as on main."
// So until the capabilities have answered with a part to show, a failed read or a 401 shows nothing. Once the card has
// shown, a failed capabilities refresh keeps it, marked "Not refreshed since <time>" with Try again, and a 401 says to
// sign in again. The reviews shared with you, the supervisors, the staff you review and the list each govern their own
// part, on the cards' rules (the lead, 23 and 24 Nov 2026): a failed first read says so, with Try again, never "No
// reviews yet."; a failed refresh keeps what was shown, marked; a refused read (403/404) hides the part; a 401 says to
// sign in again; a decision's own 401/403/404 feeds the read of the part it was made on. Until the staff read first
// answers (while it loads, or when that first read fails), the staff picker offers "Everyone I review" only; after a
// failed re-read it keeps the staff from the last answer, marked.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const STATE = { draft: ["Draft", "neutral"], shared: ["Shared", "success"], superseded: ["Replaced", "warning"] };

// Each read's answer in the shape the card shows, or a failed read (never "none", never a render crash).
const pickCaps = (data) => (isRecord(data) && (!data.enabled || (Array.isArray(data.ratings) && Array.isArray(data.areas)))
  ? data : null);
const reviewsIn = (data) => (Array.isArray(data?.reviews) && data.reviews.every(isRow) ? data.reviews : null);
// The list, with whether the server cut it at its limit.
const pickList = (data) => {
  const reviews = reviewsIn(data);
  return reviews && Object.assign([...reviews], { truncated: Boolean(data.truncated) });
};
const isPerson = (p) => isRecord(p) && typeof p.user_id === "string";
const pickStaff = (data) => (Array.isArray(data?.staff) && data.staff.every(isPerson) ? data.staff : null);
const pickLines = (data) => (isRecord(data) && Array.isArray(data.staff) && data.staff.every(isPerson)
  && Array.isArray(data.supervisors) && data.supervisors.every(isPerson) ? data : null);
// Whether these capabilities give this person a part of the card to show.
const hasPart = (caps) => Boolean(caps?.enabled && (caps.can_write || caps.can_read_own || caps.can_set_supervisors));

// A part read again after a supervisor change (each new `round`), never at its first render, where it reads anyway.
function useRound(round, again) {
  const last = useRef(round);
  useEffect(() => {
    if (last.current === round) return;
    last.current = round;
    again();
  }, [round, again]);
}

// Where a part's read did not answer: the sign-in line, or that it failed, with Try again. Nothing while it loads.
function Unread({ read, what, testid, onRetry }) {
  if (read.status === "signedOut") return <SignInAgain testid={testid} />;
  if (read.status !== "failed" || read.rows) return null;
  return <ReadProblem kind="failed" what={what} testid={testid} onRetry={onRetry} retrying={read.retrying} />;
}

// Under a part whose refresh failed: what is shown is from its last answer.
function Stale({ read, testid, onRetry }) {
  if (read.status !== "failed" || !read.rows) return null;
  return <WidgetReadNote read={read} testid={testid} onRetry={onRetry} />;
}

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
  const [read, load] = useWidgetRead("/staff-reviews/capabilities", pickCaps);
  // Whether the card has shown: the last answer gave this person a part of it. Until it has, nothing is said.
  const [shown, setShown] = useState(false);
  useEffect(() => { if (read.status === "answered") setShown(hasPart(read.rows)); }, [read]);
  // Each re-read of the whole card after a supervisor change: the parts read again with the capabilities.
  const [round, setRound] = useState(0);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);

  // A decision: saved, said, then `after`. A failed one is said, unless `hear` (the read of the part it was made on)
  // took up its 401 as the sign-in line.
  const act = async (fn, done, { after, hear }) => {
    if (busy) return;
    setBusy(true);
    try { await fn(); toast.success(done); await after(); }
    catch (err) {
      const heard = hear(err);
      if (!(heard && err?.response?.status === 401)) toast.error(refusal(err, "The change could not be saved."));
    }
    finally { if (live.current) setBusy(false); }
  };
  const again = () => { setRound((n) => n + 1); return load(); };

  const caps = read.rows;
  if (read.status === "signedOut") {
    if (!shown) return null;
    return (
      <Card hover={false} className="mb-6" data-testid="staff-reviews">
        <SignInAgain testid="staff-reviews" />
      </Card>
    );
  }
  // Loading, refused, a first read that failed (nothing to show from), or no part for this person: nothing shows.
  if (!hasPart(caps)) return null;

  return (
    <Card hover={false} className="mb-6" data-testid="staff-reviews">
      {caps.can_read_own && <MyReviews areas={caps.areas} round={round} />}
      {caps.can_set_supervisors && <Supervisors round={round} busy={busy} act={act} again={again} />}
      {caps.can_write && <Manage caps={caps} round={round} busy={busy} act={act} />}
      <Stale read={read} testid="staff-reviews" onRetry={load} />
    </Card>
  );
}

function MyReviews({ areas, round }) {
  const [read, load] = useWidgetRead("/staff-reviews/mine", reviewsIn);
  useRound(round, load);
  if (read.status === "refused") return null;
  const mine = read.rows;
  return (
    <div className="mb-4" data-testid="staff-reviews-mine">
      <div className="label-eyebrow-muted mb-2">My performance reviews</div>
      {!mine ? <Unread read={read} what="Reviews shared with you" testid="staff-reviews-mine" onRetry={load} />
        : mine.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No reviews have been shared with you.</div>
        : mine.map((r) => (
          <div key={r.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 mb-2" data-testid={`staff-review-mine-${r.id}`}>
            <ReviewBody review={r} areas={areas} />
          </div>
        ))}
      <Stale read={read} testid="staff-reviews-mine" onRetry={load} />
    </div>
  );
}

function Supervisors({ round, busy, act, again }) {
  const [read, load, , hear] = useWidgetRead("/staff-reviews/supervisors", pickLines);
  useRound(round, load);
  if (read.status === "loading" || read.status === "refused") return null;
  const lines = read.rows;
  const assign = (p, supervisor) => act(() => api.put(`/staff-reviews/supervisors/${p.user_id}`,
    { version: p.version, supervisor_user_id: supervisor || null }), "Supervisor saved.", { after: again, hear: (err) => hear(err, p.user_id) });
  return (
    <div className="mb-4" data-testid="staff-reviews-supervisors">
      <div className="label-eyebrow-muted mb-2">Supervisors</div>
      {!lines ? <Unread read={read} what="Supervisors" testid="staff-reviews-supervisors" onRetry={load} /> : <>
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
      </>}
      <Stale read={read} testid="staff-reviews-supervisors" onRetry={load} />
    </div>
  );
}

function Manage({ caps, round, busy, act }) {
  const { user } = useAuth() || {};
  const [staffRead, loadStaff] = useWidgetRead("/staff-reviews/staff", pickStaff);
  const [subject, setSubject] = useState("");
  // Whose reviews are listed: the staff member last chosen, or everyone (""). A decision then lists the one chosen.
  const [listed, setListed] = useState("");
  const config = useMemo(() => ({ params: listed ? { subject_user_id: listed } : {} }), [listed]);
  const [list, loadList, drop, hear] = useWidgetRead("/staff-reviews", pickList, config);
  const [form, setForm] = useState(null);
  // Whether the list shown was cut at its limit, as its answer said; a review dropped from it leaves it as cut.
  const [cut, setCut] = useState(false);
  useEffect(() => {
    if (!list.rows) setCut(false);
    else if ("truncated" in list.rows) setCut(list.rows.truncated);
  }, [list.rows]);
  // After a supervisor change: the form closes, and everyone's reviews and the staff you review are read again.
  const reread = useCallback(() => {
    setForm(null);
    loadStaff();
    if (listed) setListed(""); else loadList();
  }, [listed, loadStaff, loadList]);
  useRound(round, reread);

  const show = (who) => { if (who === listed) return loadList(); setListed(who); return undefined; };
  const overallChoices = caps.ratings.filter((r) => caps.overall_allows_does_not_apply || r.value !== "does_not_apply");
  const blank = (who, supersedes = null) => ({ subject_user_id: who, period_start: "", period_end: "", overall: "",
    areas: Object.fromEntries(caps.areas.map((a) => [a.key, ""])), comment: "", supersedes });
  const fromReview = (r) => ({ id: r.id, version: r.version, subject_user_id: r.subject_user_id, period_start: r.period_start,
    period_end: r.period_end, overall: r.overall, areas: { ...r.areas }, comment: r.comment || "", supersedes: r.supersedes });
  const pick = (who) => { setSubject(who); setForm(null); show(who); };
  // `gone`: the decision, once the server confirms it, takes the review off the list.
  const decide = (fn, done, id, gone = false) => act(fn, done, {
    after: () => { if (gone) drop(id); setForm(null); return show(subject); }, hear: (err) => hear(err, id) });
  const save = (e) => {
    e.preventDefault();
    const body = { period_start: form.period_start, period_end: form.period_end, overall: form.overall, areas: form.areas,
      comment: form.comment, supersedes: form.supersedes };
    decide(() => (form.id ? api.put(`/staff-reviews/${form.id}`, { ...body, version: form.version })
      : api.post("/staff-reviews", { ...body, subject_user_id: form.subject_user_id })), "Draft saved.", form.id);
  };
  const share = (r) => decide(() => api.post(`/staff-reviews/${r.id}/share`, { version: r.version }), "Review shared. Only supervisors see it until you make it visible.", r.id);
  // The lead (24 Nov 2026): "On a successful decision, drop that one row at once, whatever the refresh then does." The
  // row a decision takes off the list is a discarded draft; a shared review, or one made visible, stays listed.
  const discard = (r) => decide(() => api.post(`/staff-reviews/${r.id}/discard`, { version: r.version }), "Draft discarded.", r.id, true);
  const visible = (r, on) => decide(() => api.post(`/staff-reviews/${r.id}/visibility`, { version: r.version, visible: on }),
    on ? `${r.subject_name} can now see this review.` : `This review is hidden from ${r.subject_name}.`, r.id);
  const staff = staffRead.rows || [];
  const reviewable = new Set(staff.map((p) => p.user_id));
  const reviews = list.rows;

  return (
    <div data-testid="staff-reviews-manage">
      <div className="label-eyebrow-muted mb-2">Performance reviews</div>
      {staffRead.status !== "refused" && staffRead.status !== "signedOut" && (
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
      )}
      <Unread read={staffRead} what="Staff members you review" testid="staff-reviews-staff" onRetry={loadStaff} />
      <Stale read={staffRead} testid="staff-reviews-staff" onRetry={loadStaff} />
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
      {reviews && cut && <div className="text-[12px] text-equine-inkMuted mb-2" data-testid="staff-reviews-truncated">
        Showing the most recent reviews only. Choose a staff member to see theirs.</div>}
      {!reviews ? <Unread read={list} what="Reviews" testid="staff-reviews-list" onRetry={loadList} />
        : reviews.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No reviews yet.</div> : reviews.map((r) => {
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
                    onClick={() => visible(r, !r.visible_to_employee)}>
                    {r.visible_to_employee ? `Hide from ${r.subject_name}` : `Make visible to ${r.subject_name}`}</button>}
                  {r.can_set_visibility && <button type="button" className="btn-secondary" disabled={busy} data-testid={`staff-review-replace-${r.id}`}
                    onClick={() => { setSubject(r.subject_user_id); setForm(blank(r.subject_user_id, r.id)); }}>Write a replacement</button>}
                </>}
              </div>
            </div>
          );
        })}
      <Stale read={list} testid="staff-reviews-list" onRetry={loadList} />
    </div>
  );
}
