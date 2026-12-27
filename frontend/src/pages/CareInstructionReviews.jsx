import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, fmtDateTime } from "../lib/api";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { useAuth } from "../context/AuthContext";
import {
  INSTRUCTION_REVIEW_LEAD_ROLES, MINE, REVIEWS_HOME, URGENT_ALONE, reviewSelected, reviewVersion,
} from "../lib/instructionReviews";

// FF-08-R005: a worker reads a horse's changed care instructions and records that they have read that version.
// Barn leads read who has reviewed the current version of a horse's instructions. The server decides who must
// review, which version is current, what was changed and whether "done" is held (C65); this page shows what it says.

const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-silver/20 text-equine-ink hover:text-equine-silver hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";
const card = "rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4";
const SOURCES = { care_plan_change: "Care plan change", care_profile_edit: "Care profile edit",
  stall_rest_started: "Stall rest started", stall_rest_ended: "Stall rest ended" };
const STATUS = { open: "Waiting for review", reviewed: "Reviewed", superseded: "Replaced by a newer version",
  unassigned: "No longer on this horse's tasks" };

const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
const errorCode = (e) => e?.response?.data?.detail?.code;

// "feeding.amount" -> "Feeding: amount"; "stall_rest" -> "Stall rest".
export const pathLabel = (path) => {
  const [section, field] = String(path || "").split(".");
  const words = (s) => s.replace(/_/g, " ");
  const head = words(section).replace(/^\w/, (c) => c.toUpperCase());
  return field ? `${head}: ${words(field)}` : head;
};

function Header({ eyebrow, title }) {
  return (
    <header className="space-y-2">
      <div className="label-eyebrow">{eyebrow}</div>
      <h1 className="text-3xl sm:text-4xl font-serif text-equine-silver"><FeatureHomeTitle>{title}</FeatureHomeTitle></h1>
    </header>
  );
}

function Unavailable() {
  return (
    <div className="max-w-2xl mx-auto px-4 py-10" data-testid="instruction-reviews-unavailable">
      <p className="text-equine-ink">Instruction reviews are not available here.</p>
    </div>
  );
}

// Only the newest read is applied, so a slower earlier reload never shows an older list over a newer one.
function useLoad(url, offWhen404) {
  const [state, setState] = useState({ loading: true, data: null, error: null, off: false, missing: false });
  const seq = useRef(0);
  const load = useCallback(() => {
    const mine = ++seq.current;
    api.get(url)
      .then((r) => mine === seq.current && setState({ loading: false, data: r.data, error: null, off: false, missing: false }))
      .catch((e) => mine === seq.current && setState({ loading: false, data: null, off: offWhen404 && e?.response?.status === 404,
        missing: e?.response?.status === 404, error: errorText(e, "Could not load the instruction reviews.") }));
  }, [url, offWhen404]);
  useEffect(() => {
    load();
    return () => { seq.current += 1; };
  }, [load]);
  return [state, load];
}

function ChangeList({ changes }) {
  return (
    <ol className="space-y-3 mt-3">
      {(changes || []).map((c) => (
        <li key={c.id} className="border-l-2 border-equine-silver/20 pl-3" data-testid={`instruction-change-${c.version}`}>
          <div className="text-sm text-equine-inkMuted">
            Version {c.version} · {SOURCES[c.source] || c.source}
            {c.urgent ? <span className="ml-2 uppercase tracking-[0.16em] text-equine-clay">Urgent</span> : null}
            {c.created_by_name ? ` · ${c.created_by_name}` : ""}{c.created_at ? ` · ${fmtDateTime(c.created_at)}` : ""}
          </div>
          <div className="text-sm text-equine-ink mt-1">{(c.paths || []).map(pathLabel).join(", ")}</div>
          {c.reason ? <p className="text-sm text-equine-ink mt-1">{c.reason}</p> : null}
        </li>
      ))}
    </ol>
  );
}

// The approved words for a review item on a merged profile; urgency is said in words, not by colour alone.
export const MERGED_LINE = "This profile was merged into another horse, and its care instructions changed. That change still applies to the work you have from it.";
export const MERGED_URGENT = "Review it before you mark that work done.";
// A merged profile with an urgent change and no work of theirs from it (no moved tasks): held through the whole-stay
// rule, or an open urgent need there while merge moves are off. Never "the work you have from it" (the lead's words,
// 15 Nov 2026).
export const MERGED_NO_WORK = "This horse has an urgent change you haven't reviewed. Review it before you mark any work on this horse done.";

const sentence = (text) => text.replace(/^\w/, (c) => c.toUpperCase());

// What the server said about each change reviewed together, as one status line: how many were reviewed, then each
// one it refused, in the words a single review uses where it has them.
export function selectedWords(answers, chosen) {
  const name = (id) => (chosen.find((c) => c.horse_id === id) || {}).horse_name || "this horse";
  const reviewed = answers.filter((a) => a.status === "reviewed" || a.status === "replayed");
  const lines = [];
  if (reviewed.length === 1) {
    lines.push(sentence(`You have reviewed ${name(reviewed[0].horse_id)}'s instructions, version ${reviewed[0].version}.`));
  } else if (reviewed.length > 1) {
    lines.push(`You have reviewed the instructions for ${reviewed.length} horses.`);
  }
  answers.filter((a) => a.status === "refused").forEach((a) => {
    const code = a.detail?.code;
    const horse = name(a.horse_id);
    if (code === URGENT_ALONE) lines.push(sentence(`${horse} has an urgent change. Review it on its own.`));
    else if (code === "instruction_version_superseded") lines.push(sentence(`${horse}'s instructions changed again. Review the newest version.`));
    else if (code === "instruction_review_not_needed") lines.push(`There is no review waiting for you on ${horse} now.`);
    else lines.push(sentence(`${horse}: ${typeof a.detail === "string" ? a.detail : a.detail?.message || "Your review could not be saved. Try again."}`));
  });
  return lines.join(" ");
}

function ReviewCard({ item, lead, onDone, pickable, picked, onPick }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    setNote(null);
    try {
      await reviewVersion(item.horse_id, item.version);
      onDone(`You have reviewed ${item.horse_name || "this horse"}'s instructions, version ${item.version}.`);
    } catch (e) {
      const code = errorCode(e);
      if (code === "instruction_version_superseded" || code === "instruction_review_not_needed") {
        onDone(code === "instruction_version_superseded"
          ? `${item.horse_name || "This horse"}'s instructions changed again. Review the newest version.`
          : `There is no review waiting for you on ${item.horse_name || "this horse"} now.`);
      } else if (code === "horse_merged") {
        // FF-06-R005: the profile was merged and there is nothing left to review here; the server names where it went.
        onDone(errorText(e, `${item.horse_name || "This horse"} was merged into another horse; there is nothing to review here.`));
      } else {
        setNote(errorText(e, "Your review could not be saved. Try again."));
      }
    } finally {
      setBusy(false);
    }
  };
  const horseLink = `/horses/${encodeURIComponent(item.horse_id)}?tab=care#care-plan`;
  // Design B (the lead, 13 Nov 2026): a profile merged into another whose change still applies to work that moved.
  const merged = Boolean(item.merged_into);
  return (
    <li className={card} data-testid={`instruction-review-${item.horse_id}`}>
      {pickable ? (
        <label className="min-h-11 inline-flex items-center gap-2 text-sm text-equine-ink">
          <input type="checkbox" className="h-5 w-5" checked={picked} onChange={(e) => onPick(e.target.checked)}
            data-testid={`instruction-review-pick-${item.horse_id}`} />
          Select {item.horse_name || "this horse"}
        </label>
      ) : null}
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <div className="text-equine-silver font-serif text-lg">{item.horse_name || "Horse"}</div>
        {merged ? (
          <span className="text-sm text-equine-inkMuted" data-testid={`instruction-review-merged-into-${item.horse_id}`}>
            {item.merged_into.name ? `merged into ${item.merged_into.name}` : "merged into another horse"}
          </span>
        ) : null}
        {item.urgent ? (
          <span className="text-sm uppercase tracking-[0.06em] text-equine-clay" data-testid={`instruction-review-urgent-${item.horse_id}`}>
            {merged ? "Urgent" : "Urgent: review before marking this horse's tasks done"}
          </span>
        ) : null}
      </div>
      {merged ? (
        <p className="text-sm text-equine-ink mt-1" data-testid={`instruction-review-merged-${item.horse_id}`}>
          {item.urgent && !(item.task_ids || []).length ? MERGED_NO_WORK
            : item.urgent ? `${MERGED_LINE} ${MERGED_URGENT}` : MERGED_LINE}
        </p>
      ) : null}
      <p className="text-sm text-equine-inkMuted mt-1">
        {(item.changes || []).length > 1
          ? `${item.changes.length} changes since you last reviewed this horse. Version ${item.version} is current.`
          : `Version ${item.version} is current.`}
      </p>
      <ChangeList changes={item.changes} />
      <div className="flex flex-wrap gap-3 mt-4">
        <Link to={horseLink} className="min-h-11 inline-flex items-center text-sm underline">Open the current care plan</Link>
        {lead ? (
          <Link to={`${REVIEWS_HOME}/horses/${encodeURIComponent(item.horse_id)}`} className="min-h-11 inline-flex items-center text-sm underline">
            Who has reviewed
          </Link>
        ) : null}
        <button type="button" className={button} onClick={confirm} disabled={busy} data-testid={`instruction-review-confirm-${item.horse_id}`}>
          I have read version {item.version}
        </button>
      </div>
      {note ? <p role="alert" className="text-equine-ink mt-2">{note}</p> : null}
    </li>
  );
}

export function InstructionReviewsPage() {
  const { user } = useAuth();
  const lead = INSTRUCTION_REVIEW_LEAD_ROLES.includes(user?.role);
  const [state, reload] = useLoad(MINE, true);
  const [message, setMessage] = useState({ text: "", n: 0 });
  const status = useRef(null);
  // Focus moves to the status line once its new text has rendered, since the card just reviewed (and its button)
  // leaves the list.
  useEffect(() => { if (message.n) status.current?.focus(); }, [message.n]);
  // FF-09-R007: routine changes can be reviewed together; each pick names the version shown on its card.
  const [picks, setPicks] = useState({});
  const [groupBusy, setGroupBusy] = useState(false);
  const [groupNote, setGroupNote] = useState(null);
  if (state.off) return <Unavailable />;
  const items = state.data?.items || [];
  const done = (text) => { setMessage((m) => ({ text, n: m.n + 1 })); reload(); };
  const routine = items.filter((i) => !i.urgent);
  const grouping = routine.length > 1;
  const chosen = routine.filter((i) => picks[i.horse_id] === i.version);
  const pick = (i, on) => setPicks((p) => {
    const next = { ...p };
    if (on) next[i.horse_id] = i.version; else delete next[i.horse_id];
    return next;
  });
  const reviewPicked = async () => {
    if (groupBusy || !chosen.length) return;
    setGroupBusy(true);
    setGroupNote(null);
    try {
      const { data } = await reviewSelected(chosen);
      setPicks({});
      done(selectedWords(Array.isArray(data?.items) ? data.items : [], chosen));
    } catch (e) {
      setGroupNote(e?.response?.status === 404
        ? "Reviewing changes together is not available here yet. Review each one on its own."
        : errorText(e, "Your reviews could not be saved. Try again."));
    } finally {
      setGroupBusy(false);
    }
  };
  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="instruction-reviews-page">
      <Header eyebrow="Care" title="Changed Care Instructions" />
      <p className="text-equine-inkMuted text-sm">
        When a horse you care for has its instructions changed, read what changed and record that you have read it.
        A shift handoff does not count as this review. An urgent change must be reviewed before you mark that
        horse's tasks done; you can still record that a task was not done.
      </p>
      {/* Always rendered and visible to assistive technology, so a new message is announced. */}
      <p role="status" ref={status} tabIndex={-1} className="text-equine-ink min-h-0 focus:outline-none" data-testid="instruction-reviews-message">{message.text}</p>
      {state.loading ? <p className="text-equine-inkMuted">Loading…</p> : null}
      {state.error && !state.loading ? <p role="alert" className="text-equine-ink">{state.error}</p> : null}
      {!state.loading && !state.error && !items.length ? (
        <p className="text-equine-inkMuted" data-testid="instruction-reviews-empty">No changed instructions are waiting for you.</p>
      ) : null}
      {grouping ? (
        <div className="space-y-2" data-testid="instruction-reviews-together">
          <p className="text-sm text-equine-inkMuted">
            You can review routine changes together: select each one you have read, then Review Selected. An urgent
            change is reviewed on its own.
          </p>
          <button type="button" className={button} onClick={reviewPicked} disabled={groupBusy || !chosen.length}
            data-testid="instruction-reviews-review-selected">
            Review Selected{chosen.length ? ` (${chosen.length})` : ""}
          </button>
          {groupNote ? <p role="alert" className="text-equine-ink">{groupNote}</p> : null}
        </div>
      ) : null}
      <ul className="grid gap-3">
        {items.map((item) => (
          <ReviewCard key={`${item.horse_id}-${item.version}`} item={item} lead={lead} onDone={done}
            pickable={grouping && !item.urgent} picked={picks[item.horse_id] === item.version}
            onPick={(on) => pick(item, on)} />
        ))}
      </ul>
    </div>
  );
}

export function InstructionReviewStatus() {
  const { horseId } = useParams();
  const [state] = useLoad(`${REVIEWS_HOME}/horses/${encodeURIComponent(horseId || "")}`, false);
  if (state.missing && !state.data) {
    return (
      <div className="max-w-2xl mx-auto px-4 py-10" data-testid="instruction-review-status-missing">
        <p className="text-equine-ink">This horse's review status is not available.</p>
      </div>
    );
  }
  const data = state.data;
  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="instruction-review-status">
      <Header eyebrow="Care" title={data?.horse_name ? `${data.horse_name}: Instruction Reviews` : "Instruction Reviews"} />
      <Link to={REVIEWS_HOME} className="min-h-11 inline-flex items-center text-sm underline">Back to changed instructions</Link>
      {state.loading ? <p className="text-equine-inkMuted">Loading…</p> : null}
      {state.error && !state.loading ? <p role="alert" className="text-equine-ink">{state.error}</p> : null}
      {data && !data.current ? <p className="text-equine-inkMuted" data-testid="instruction-review-status-none">No instruction changes have been recorded for this horse here.</p> : null}
      {data?.current ? (
        <section className={card}>
          <div className="text-sm text-equine-inkMuted">Current version {data.current.version}</div>
          <ul className="mt-3 space-y-2">
            {(data.needs || []).map((n) => (
              <li key={n.worker_id} className="text-sm text-equine-ink" data-testid={`instruction-review-need-${n.worker_id}`}>
                {n.worker_name || "Staff member"}: {STATUS[n.status] || n.status}
                {n.urgent && n.status === "open" ? " (urgent)" : ""}
                {n.reviewed_at ? ` · ${fmtDateTime(n.reviewed_at)}` : ""}
              </li>
            ))}
            {!(data.needs || []).length ? <li className="text-sm text-equine-inkMuted">Nobody is waiting to review this version. The person who made a change is not asked to review it.</li> : null}
          </ul>
        </section>
      ) : null}
      {(data?.history || []).length ? (
        <section className={card}>
          <div className="label-eyebrow">Recent Changes</div>
          <ChangeList changes={data.history} />
        </section>
      ) : null}
    </div>
  );
}
