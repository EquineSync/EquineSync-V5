import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

// FF-08-R005: review of a changed care instruction (core/care_instruction_reviews.py). Its routes are mounted only
// where CARE_INSTRUCTION_REVIEWS_ENABLED is on, so the worker's own list answers whether they are here (404 when
// off; only the list's own shape counts as on). The server decides who must review what, which version is current
// and whether a task's "done" is held (C65); this file only reads and shows what it says.
export const MINE = "/care/instruction-reviews/mine";
export const REVIEWS_HOME = "/care/instruction-reviews";

// Barn staff are the people asked to review; barn leads (management and trainers) may also read a horse's status.
export const INSTRUCTION_REVIEW_STAFF_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
export const INSTRUCTION_REVIEW_LEAD_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];

let probe = null;

// Asked once per page load for the menu; a "not here" answer is kept, any other failure is asked again next time.
export function instructionReviewsAvailable() {
  if (!probe) {
    probe = Promise.resolve()
      .then(() => api.get(MINE))
      .then((response) => Array.isArray(response?.data?.items))
      .catch((e) => {
        if (e?.response?.status !== 404) probe = null;
        return false;
      });
  }
  return probe;
}

export function resetInstructionReviewsAvailable() {
  probe = null;
}

// Asked again when the window regains focus, so a failed first probe (not a "not here") does not hide the menu item
// for the rest of the session.
export function useInstructionReviewsAvailable(enabled = true) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    const ask = () => instructionReviewsAvailable().then((value) => { if (live) setAvailable(value); });
    ask();
    window.addEventListener("focus", ask);
    return () => { live = false; window.removeEventListener("focus", ask); };
  }, [enabled]);
  return available;
}

// The worker's reviews to do (open needs, and horses an unread urgent change holds them on), keyed by horse:
// { [horseId]: { version, urgent, horseName, taskIds } }. taskIds are the worker's tasks that a merge moved off that
// profile (design B): they follow its change as its own tasks do.
export function reviewsByHorse(items) {
  const out = {};
  for (const item of items || []) {
    if (!item?.horse_id) continue;
    const prior = out[item.horse_id];
    out[item.horse_id] = { version: item.version, urgent: Boolean(item.urgent) || Boolean(prior?.urgent),
      horseName: item.horse_name || prior?.horseName || null,
      taskIds: [...new Set([...(prior?.taskIds || []), ...(Array.isArray(item.task_ids) ? item.task_ids : [])])] };
  }
  return out;
}

// The horses whose urgent change the worker has not reviewed and that hold this task: its own horses, and a merged
// profile it came from. The server holds "done" on them (C65).
export function urgentHeldHorses(task, byHorse) {
  const own = (task?.linked_horse_ids || []).filter((id) => byHorse?.[id]?.urgent);
  const from = task?.id ? Object.keys(byHorse || {}).filter((id) => byHorse[id]?.urgent && byHorse[id].taskIds?.includes(task.id)) : [];
  return [...new Set([...own, ...from])];
}

const NONE = { available: false, items: [], byHorse: {} };
// A failed check says nothing new about the worker's existing holds.
const keepUnchecked = (previous) => ({ ...previous, unchecked: true, retrying: false });
const hasId = (value) => typeof value === "string" && value.trim().length > 0;

function canReadHold(row) {
  if (!hasId(row?.horse_id) || typeof row.urgent !== "boolean") return false;
  // Ordinary rows can omit task_ids. A merged profile includes them even when the destination is withheld.
  if ("merged_into" in row || "task_ids" in row) {
    return Array.isArray(row.task_ids) && row.task_ids.every(hasId);
  }
  return true;
}

// A fresh read of the worker's reviews to do, for Today and the four engine task pages. Read again when the window regains
// focus or the page asks (after a sync failure), so a change recorded or reviewed elsewhere shows here. Only the
// newest read is applied; a "not here" (404) clears it, any other failure keeps what was last read (before any answer,
// the check has not run: `unchecked`).
export function useMyInstructionReviews(enabled = true) {
  const [state, setState] = useState(NONE);
  const seq = useRef(0);
  const inFlight = useRef(false);
  const load = useCallback(({ force = false } = {}) => {
    // Coming back to the tab fires focus and visibilitychange together: a read already on its way serves both.
    if (!force && inFlight.current) return;
    inFlight.current = true;
    const mine = ++seq.current;
    // FF-01-R006 (R006-1b), the lead (23 Nov 2026): until a read answers, the check has not run (`unchecked`), which
    // Today says, with Try again (`retrying` while one is on its way). It never reads as "nothing to review".
    setState((previous) => (previous.unchecked ? { ...previous, retrying: true } : previous));
    api.get(MINE)
      .then((r) => {
        if (mine !== seq.current) return;
        const items = r?.data?.items;
        if (Array.isArray(items) && items.every(canReadHold)) {
          setState({ available: true, items, byHorse: reviewsByHorse(items), answered: true });
        } else {
          setState(keepUnchecked);
        }
      })
      .catch((e) => {
        if (mine !== seq.current) return;
        if (e?.response?.status === 404) setState(NONE);
        else setState(keepUnchecked);
      })
      .finally(() => { if (mine === seq.current) inFlight.current = false; });
  }, []);
  useEffect(() => {
    if (!enabled) return undefined;
    load({ force: true });
    const onFocus = () => load();
    const onVisible = () => { if (document.visibilityState !== "hidden") load(); };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      seq.current += 1;   // a read still on its way is never applied after the page leaves
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, load]);
  return { ...state, reload: useCallback(() => load({ force: true }), [load]) };
}

// The hold, in the server's own words (core/care_instruction_reviews.HOLD_MESSAGE): one sentence true in every case,
// for a task whose own instructions did not change and for work moved to the kept horse (the lead, 15 Nov 2026).
export const HOLD_SENTENCE = "An urgent care change you have not reviewed yet covers this task. Review it before you mark the task done.";

// Outcomes that say the care was done; an unreviewed urgent change holds only these (C65). Not done, refused and
// an issue still record.
export const HOLD_OUTCOMES = ["done", "partial"];

// The worker's reviews to do plus the client side of the C65 hold, shared by Today and the engine task pages, so the
// rule is the same on each. Their toast names the horse whose instructions changed (true in every case); Turnout's
// held line prints HOLD_SENTENCE, the server's own refusal. The server enforces the hold whatever this says.
export function useInstructionReviewHold(enabled = true) {
  const reviews = useMyInstructionReviews(enabled);
  const { byHorse } = reviews;
  const isHeld = useCallback((task, outcome = "done") =>
    HOLD_OUTCOMES.includes(outcome) && urgentHeldHorses(task, byHorse).length > 0, [byHorse]);
  const message = useCallback((tasks, horses = {}) => {
    const names = [...new Set(tasks.flatMap((task) => urgentHeldHorses(task, byHorse))
      .map((id) => horses[id]?.name || byHorse[id]?.horseName || "a horse"))].join(", ");
    return `Care instructions for ${names} changed urgently. Review the change before marking ${tasks.length > 1 ? "those tasks" : "this task"} done.`;
  }, [byHorse]);
  return { ...reviews, isHeld, message };
}

// The task ids of queue items that failed since the last snapshot (``seen`` is the previous snapshot's failed ids,
// or null for the first one, which only sets the baseline). A newly refused record may be the server's hold.
export function newlyRefused(queue, seen) {
  const failedItems = (queue || []).filter((item) => item.state === "failed");
  const failed = new Set(failedItems.map((item) => item.id));
  const fresh = seen ? failedItems.filter((item) => !seen.has(item.id)) : [];
  const taskIds = new Set(fresh.flatMap((item) => (item.kind === "bulk" ? item.task_ids || [] : [item.task_id])));
  return { failed, taskIds };
}

// Drop the optimistic "done" or "skipped" of tasks the server just refused, so they never read as recorded.
export const withoutRefused = (optimistic, taskIds) => {
  if (![...taskIds].some((tid) => tid in optimistic)) return optimistic;
  const next = { ...optimistic };
  taskIds.forEach((tid) => { delete next[tid]; });
  return next;
};

export const reviewVersion = (horseId, version) =>
  api.post(`${REVIEWS_HOME}/horses/${encodeURIComponent(horseId)}/review`, { version });

// FF-09-R007 (QR-063): routine changes reviewed together. The server answers each item on its own, in the order
// sent, and refuses an urgent one (URGENT_ALONE): that one is reviewed with its own button.
export const URGENT_ALONE = "instruction_review_urgent_alone";
export const reviewSelected = (items) =>
  api.post(`${REVIEWS_HOME}/review-selected`, { items: items.map(({ horse_id: id, version }) => ({ horse_id: id, version })) });
