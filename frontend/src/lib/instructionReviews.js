import { useCallback, useEffect, useState } from "react";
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

export function useInstructionReviewsAvailable(enabled = true) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    instructionReviewsAvailable().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [enabled]);
  return available;
}

// The worker's open reviews keyed by horse: { [horseId]: { version, urgent, horseName } }.
export function reviewsByHorse(items) {
  const out = {};
  for (const item of items || []) {
    if (!item?.horse_id) continue;
    const prior = out[item.horse_id];
    out[item.horse_id] = { version: item.version, urgent: Boolean(item.urgent) || Boolean(prior?.urgent),
      horseName: item.horse_name || prior?.horseName || null };
  }
  return out;
}

// The horses on this task whose urgent change the worker has not reviewed: the server holds "done" on them (C65).
export function urgentHeldHorses(task, byHorse) {
  return (task?.linked_horse_ids || []).filter((id) => byHorse?.[id]?.urgent);
}

// A fresh read of the worker's open reviews, for pages that act on them (Today). Off here: an empty map.
export function useMyInstructionReviews(enabled = true) {
  const [state, setState] = useState({ available: false, items: [], byHorse: {} });
  const load = useCallback(() => {
    let live = true;
    api.get(MINE)
      .then((r) => {
        const items = Array.isArray(r?.data?.items) ? r.data.items : null;
        if (live) setState(items ? { available: true, items, byHorse: reviewsByHorse(items) } : { available: false, items: [], byHorse: {} });
      })
      .catch(() => live && setState((s) => (s.available ? s : { available: false, items: [], byHorse: {} })));
    return () => { live = false; };
  }, []);
  useEffect(() => (enabled ? load() : undefined), [enabled, load]);
  return { ...state, reload: load };
}

export const reviewVersion = (horseId, version) =>
  api.post(`${REVIEWS_HOME}/horses/${encodeURIComponent(horseId)}/review`, { version });
