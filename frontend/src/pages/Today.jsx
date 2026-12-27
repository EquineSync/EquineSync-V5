import React, { useEffect, useMemo, useState, useCallback, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { prepareTaskCompletions } from "../lib/writeQueue";
import { api } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import {
  enqueueComplete, enqueueSkip, enqueueBulkComplete,
  subscribeSyncState, getPendingForTask,
} from "../lib/taskSync";
import { PageHeader, Empty } from "../components/Primitives";
import { Check, Sparkles, Layers } from "lucide-react";
import { Button } from "../components/ui/button";
import { toast } from "sonner";
import { dosesLeftToMedications } from "../lib/doseOutcomes";
import { completes, isTurnout, labelOf, optimisticStatus, reasonOf } from "../lib/taskOutcomes";
import { emptyChoice, outcomeReady } from "../components/today/TaskOutcomeForm";

// C58: where dose outcomes are on, a dose says the amount given, so it is recorded on the Medications screen. Asked only
// when a dose is being recorded here, so a page with none makes no extra request.
const DOSE_ON_MEDICATIONS = "Record doses on the Medications screen, with the amount actually given.";

import { CATEGORY_META, GROUP_ORDER } from "../lib/todayMeta";
import { SyncHeaderBadge } from "../components/today/SyncBadges";
import SyncConflictsCard from "../components/SyncConflictsCard";
import ScheduleConflictsCard from "../components/ScheduleConflictsCard";
import CareWatch from "../components/CareWatch";
import ManagerPulse from "../components/ManagerPulse";
import CareHomeLink from "../components/CareHomeLink";
import LegacyNotesReview from "../components/LegacyNotesReview";
import PendingWrites from "../components/PendingWrites";
import LastSyncedBadge from "../components/today/LastSyncedBadge";
import TodayGroup from "../components/today/TodayGroup";
import OperationalResources from "../components/OperationalResources";
import { feedInstructionBinding } from "../hooks/useFeedInstructionReview";
import DayPlanCard from "../components/DayPlanCard";
import ShiftChangesCard from "../components/ShiftChangesCard";
import RehabReviewItems from "../components/RehabReviewItems";
import DocumentReviewQueue from "../components/DocumentReviewQueue";
import HeldInstructionsCheck from "../components/HeldInstructionsCheck";
import { newlyRefused, useInstructionReviewHold, withoutRefused } from "../lib/instructionReviews";
import ReadProblem from "../components/ReadProblem";
import SignInAgain from "../components/SignInAgain";
import WidgetBoundary from "../components/WidgetBoundary";
import { readFailure } from "../lib/readFailure";
import { isBarnLead } from "../lib/barnLeads";
import { useReassignForms } from "../components/today/ReassignTask";

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): Today's own task read answered in its own shape, never a crash: its
// groups, each (where given) a list of task records with their own ids; and the horses, a list of records.
const isRecord = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
// The fields the task card shows: its title and role as text; its category and status as keys (never one every object
// inherits, such as "__proto__"), each or absent.
const isText = (value) => value == null || typeof value === "string";
const isKey = (value) => value == null || (typeof value === "string" && !(value in Object.prototype));
const isIdList = (value) => value == null || (Array.isArray(value) && value.every((id) => typeof id === "string"));
const isTask = (task) => isRecord(task) && typeof task.id === "string" && task.id.length > 0
  && isText(task.title) && isText(task.assignee_role) && isText(task.scheduled_at) && isKey(task.category) && isKey(task.status)
  && isIdList(task.linked_horse_ids);
const readableDay = (day) => isRecord(day) && isRecord(day.groups)
  && GROUP_ORDER.every((key) => day.groups[key] === undefined
    || (Array.isArray(day.groups[key]) && day.groups[key].every(isTask)));
// The horses: a list of records, possibly empty. Null or anything else is unreadable, never an empty barn.
const readableHorses = (rows) => Array.isArray(rows) && rows.every(isRecord);
// One read's answer, checked as it arrives: an answer in a shape this page cannot read is a failed read at once.
const readAs = (request, readable, problem) => request.then((response) => {
  if (!readable(response?.data)) throw new Error(problem);
  return response.data;
});
// How much of the display a failed read ends: a failed read keeps the tasks, a refusal removes them, and an ended
// sign-in removes them and asks for a new one. Of two reads' failures, the one that ends more is the one said.
const FINALITY = { failed: 0, refused: 1, signedOut: 2 };
// While the held-instruction check could not run, a completion is sent but not called settled (the server holds).
const UNCHECKED_ONE = "Sent. Held instructions couldn't be checked, so this may still be refused.";
const UNCHECKED_MANY = "sent. Held instructions couldn't be checked, so these may still be refused.";

/**
 * Today — the unified operational hub. State + composition only; visual
 * components live under components/today/*. Behaviour preserved exactly:
 * one-thumb workflows, offline-tolerant sync queue, optimistic UI.
 */
export default function Today() {
  const location = useLocation();
  // FF-29-R005 PR 1: a link to /today?missId= followed from the manager pulse brings that miss, and its acknowledge
  // form, into view: on a phone the miss is below the pulse, which can be long. Care's list may not have the miss yet
  // (arriving from another page, or still reading), so where the browser can watch for it Today waits for its row, for
  // up to 30 seconds, and brings it into view once. The reader scrolling, touching or typing on the page first ends the
  // wait, so the page doesn't jump under them, and Care drawing the list again later never pulls the page back.
  useEffect(() => {
    const missId = new URLSearchParams(location.search).get("missId");
    if (!missId) return undefined;
    const moves = ["wheel", "touchstart", "pointerdown", "keydown"];
    let watching = null;
    let done = false;
    const stop = () => {
      done = true;
      watching?.disconnect();
      watching = null;
      moves.forEach((name) => window.removeEventListener(name, stop, true));
    };
    const bring = () => {
      if (done) return true;
      const row = [...document.querySelectorAll("[data-testid^='care-miss-']")]
        .find((el) => el.getAttribute("data-testid") === `care-miss-${missId}`);
      if (!row) return false;
      stop();
      row.scrollIntoView?.({ block: "center" });
      return true;
    };
    moves.forEach((name) => window.addEventListener(name, stop, { capture: true, passive: true }));
    const timer = setTimeout(() => {
      if (bring() || typeof MutationObserver === "undefined") return;
      watching = new MutationObserver(bring);
      watching.observe(document.body, { childList: true, subtree: true });
    }, 0);
    const giveUp = setTimeout(stop, 30000);
    return () => { clearTimeout(timer); clearTimeout(giveUp); stop(); };
  }, [location.key, location.search]);
  const [data, setData] = useState(null);
  // FF-29-R005 (the lead, #1701 comment 7667143793): whether the manager pulse is on, as this page's own read last
  // answered (manager_pulse_enabled), taken with the timezone from a read of both the day and the horses. A refused or
  // failed refresh leaves it as it was: a card already up stays, and Today's refreshes read it no more (its own Retry, and
  // a failed boundary's Try again, still read when pressed). Until a read answers, it is off,
  // so no pulse read is sent. An ended sign-in turns it off until a read answers. The page's seal (a change of account,
  // barn or role without a reload, or a sign-in ended elsewhere) turns it off for good, since Today reads nothing more:
  // no pulse, nor the boundary of one that failed to draw (whose Try again would read again after the seal: for the new
  // account, after a change of account), stays up.
  const [pulseOn, setPulseOn] = useState(false);
  // FF-29-R005 section 2: counts the misses Care has acknowledged here, so the manager pulse reads again after each.
  const [careVersion, setCareVersion] = useState(0);
  const careChanged = useCallback(() => setCareVersion((n) => n + 1), []);
  const [horses, setHorses] = useState({});
  // Restore last-used filter from sessionStorage so a phone-lock/reopen
  // mid-feed-round doesn't wipe the current staff filter. Per OPERATIONAL_SIMULATION
  // §4.2 this saves ~30 wasted taps/day on a typical groom workflow.
  const [filter, setFilter] = useState(() => {
    try { return sessionStorage.getItem("equine_today_filter") || null; }
    catch { return null; }
  });
  const [bulkMode, setBulkMode] = useState(false);
  const [selected, setSelected] = useState(new Set());
  const [loading, setLoading] = useState(true);
  // FF-01-R006 (R006-1b): the task read that did not answer: "failed" or "refused" (lib/readFailure), else null.
  const [readFailed, setReadFailed] = useState(null);
  // FF-01-R006 (R006-1c-4): the read failure shown, as it is set, so a read's later failure can tell what its first one
  // replaced. Every change of `readFailed` goes through `showFailure`.
  const failureShown = useRef(null);
  const [cardsHidden, setCardsHidden] = useState(false);
  const showFailure = useCallback((kind, keepCardState = false) => {
    failureShown.current = kind;
    setReadFailed(kind);
    if (!keepCardState) setCardsHidden(kind === "signedOut");
    // An ended sign-in also forgets whether the pulse is on: only an answered read can say so again, so a refusal that
    // shows the cards again never brings the pulse back on an answer from before (the switch may have gone off since).
    if (!keepCardState && kind === "signedOut") setPulseOn(false);
  }, []);
  const [lastSyncedAt, setLastSyncedAt] = useState(null);
  // Optimistic overlay: { [task_id]: 'completed' | 'skipped' }
  const [optimistic, setOptimistic] = useState({});
  // FF-21-R004: the outcome recorded with each optimistic status, so an issue never reads as complete before the read.
  const [optimisticOutcome, setOptimisticOutcome] = useState({});
  // FF-21-R005: each selected row's own outcome in bulk mode, { [task_id]: choice }. Empty until the worker chooses (C5).
  const [bulkChoices, setBulkChoices] = useState({});
  // Sync state map: { [task_id]: 'queued' | 'syncing' | 'failed' }
  const [queueState, setQueueState] = useState({});
  const submissions = useRef(new Set());
  const feedReviews = useRef(new Map());
  const [,setFeedReviewVersion] = useState(0);
  // FF-01-R006 (R006-1c-4): the lock also ends the spinner and the sync time, as the engine task pages' lock ends their
  // loading. The page is sealed from then on: if the read that was out comes back, it is out of scope and shows nothing,
  // so it can never end them.
  const scope = useOperationalContext(() => { setData(null); setPulseOn(false); showFailure(null); setHorses({}); setSelected(new Set()); setBulkChoices({}); setOptimistic({}); setOptimisticOutcome({}); setQueueState({}); setLoading(false); setLastSyncedAt(null); submissions.current.clear(); feedReviews.current.clear(); });

  const { capture, requestConfig } = scope;
  // FF-08-R005 / C65: the worker's open reviews of changed care instructions (empty where reviews are off).
  const instructionReviews = useInstructionReviewHold();
  const reloadReviews = instructionReviews.reload;
  const reportFeedReview = useCallback((id,state)=>{
    const previous=feedReviews.current.get(id);
    if(previous?.binding===state.binding&&previous?.ready===state.ready)return;
    feedReviews.current.set(id,state);setFeedReviewVersion(value=>value+1);
  },[]);
  const feedReady = task => task.category !== "feed" || (
    feedReviews.current.get(task.id)?.ready === true &&
    feedReviews.current.get(task.id)?.binding === feedInstructionBinding(task,scope.user,scope.barnId)
  );
  // FF-01-R006 (R006-1b), the lead (24 Nov 2026): an answer that arrives is applied unless a newer answer has already
  // been applied, so a server slower than the 60-second poll never leaves the page waiting for ever (main applies
  // every answer). Reads are numbered as they start.
  // - `shownSeq`: the newest read whose word on the tasks is shown: its answer, or their removal (refused, signed out).
  // - `saidSeq`: the newest read whose result has been applied at all, an answer or a failure.
  // So an older failure never marks a newer answer as out of date, and an older answer never returns tasks a newer
  // read removed. An older answer that lands after a newer read merely failed is shown, marked as possibly out of date.
  const readSeq = useRef(0);
  const shownSeq = useRef(0);
  const saidSeq = useRef(0);
  // FF-01-R006 (R006-1c-4), the lead (28 Nov 2026): "C1: the 60-second poll skips while a read is out, Today only."
  // Whether the newest read started is still out, the read the spinner waits for, and how many ticks have skipped it.
  const newestOut = useRef(false);
  const ticksSkipped = useRef(0);
  const reload = useCallback(async () => {
    const scoped = capture(); if (!scoped()) return;
    const mine = ++readSeq.current;
    newestOut.current = true;
    ticksSkipped.current = 0;
    setLoading(true);
    // FF-01-R006 (R006-1b): a failed read keeps the tasks shown, marked as possibly out of date. A refused one removes
    // them, and so does a 401, which means the sign-in has ended.
    const said = (error) => {
      if (!scoped()) return;
      const kind = readFailure(error);
      // A plain failure is said unless a newer read's result is already applied. A refusal or an ended sign-in
      // removes the tasks unless a newer read's word on them is already shown: it is never lost behind a newer
      // read that merely failed.
      if (kind === "failed" ? mine < saidSeq.current : mine < shownSeq.current) return;
      saidSeq.current = Math.max(saidSeq.current, mine);
      // Removing the tasks is this read's word on them: an older answer never brings them back.
      if (kind !== "failed") shownSeq.current = mine;
      // Removing the tasks also ends bulk mode, so nothing can be sent for tasks no longer shown.
      if (kind !== "failed") { setData(null); setHorses({}); setLastSyncedAt(null); setSelected(new Set()); setBulkChoices({}); setBulkMode(false); }
      // Once the sign-in has ended, the line stays until a read shows the server accepted the session: an answer, or
      // a 403, which it gives only after the sign-in check. A failed read says nothing about the sign-in, and nor
      // does a 404, which a route that is not there gives before that check.
      const accepted = error?.response?.status === 403;
      const previous = failureShown.current;
      // A failure or a 404 supplies no new authority to remount a card hidden by a previous read.
      const keepCardState = kind === "failed" || error?.response?.status === 404;
      showFailure(previous === "signedOut" && !accepted ? previous : kind, keepCardState);
    };
    const reads = [];
    try {
      // Either read's failure, an unreadable answer included, is said as soon as it arrives: it never waits for the
      // other read, which has no timeout of its own. Each read is kept as it starts, so its refusal is still heard
      // if the other could not start.
      reads.push(readAs(api.get("/tasks/today", requestConfig), readableDay, "Today's tasks answered in a shape this page cannot read"));
      reads.push(readAs(api.get("/horses", withMergedHorses(requestConfig)), readableHorses, "The horses answered in a shape this page cannot read"));
      const [day, horseRows] = await Promise.all(reads);
      if (!scoped() || mine <= shownSeq.current) return;   // a newer answer, or the tasks' removal, is already shown
      shownSeq.current = mine;
      const newest = mine > saidSeq.current;   // no newer read has failed while this one was out
      if (newest) saidSeq.current = mine;
      // Both are read before either is kept, so tasks are never shown against another read's horses.
      const map = {};
      horseRows.forEach((h) => { map[h.id] = h; });
      prepareTaskCompletions(Object.values(day.groups || {}).flat());
      setData(day);
      setPulseOn(day?.manager_pulse_enabled === true);
      setHorses(map);
      // A newer read that failed still stands: these tasks are shown, marked as possibly out of date.
      showFailure(newest ? null : "failed");
      setLastSyncedAt(new Date());
    } catch (e) {
      console.error(e);
      said(e);
      // The other read's failure still wins when it arrives later and ends more: a refusal over a failed read, and an
      // ended sign-in over either. So such a read always removes what it may not show, in the words true of it.
      // FF-01-R006 (R006-1c-4), the lead's choice B on C4 (29 Nov 2026): "A 403 shows the server accepted the session,
      // so "Sign in again" beside it is false; the refusal wins in both orders, as the 24 Nov rule reads, and a lone 404
      // still says nothing about the session." So a later 403 is heard too while the sign-in line shows.
      const first = FINALITY[readFailure(e)];
      if (first < FINALITY.signedOut) {
        const firstWasMissing = e?.response?.status === 404;
        reads.forEach((read) => read.then(() => {
          // A readable sibling confirms the session, even if it answered before the 404. It cannot supply the
          // missing half of this reload or remount cards removed by the earlier 401.
          if (firstWasMissing && scoped() && mine === shownSeq.current && failureShown.current === "signedOut") {
            showFailure("refused", true);
          }
        }, (later) => {
          const lifts = firstWasMissing && later?.response?.status === 403;
          if (FINALITY[readFailure(later)] > first || lifts) said(later);
        }));
      }
    } finally {
      if (mine === readSeq.current) newestOut.current = false;
      if (scoped() && mine === readSeq.current) setLoading(false);   // the newest read started is back
    }
  }, [capture, requestConfig, showFailure]);

  useEffect(() => { reload(); }, [reload]);

  // FF-21-R003: each task's reassign form, kept here so a card that remounts keeps it (and an answer still out lands).
  const reassignForms = useReassignForms({ capture, requestConfig, locked: scope.locked, onChanged: reload });

  // The answer the task list could not draw. While it is still the answer held, the list is out. Bulk mode ends, as
  // on a refused refresh, so nothing is sent for tasks that are not shown. A failed refresh is then said by the
  // boundary's own line, never as "this list may be out of date" with no list on screen.
  const [undrawn, setUndrawn] = useState(null);
  const listCaught = useCallback((answer) => { setSelected(new Set()); setBulkChoices({}); setBulkMode(false); setUndrawn(answer); }, []);
  const listOut = Boolean(data) && undrawn === data;

  // Periodic light refresh — no jank.
  // FF-01-R006 (R006-1c-4): the timer skips a tick while the newest read is out, so a server slower than the poll is not
  // asked again before it answers, and the spinner ends with that answer. The lead's choice A on C1 (29 Nov 2026): "The
  // skip exists to stop overlapping reads, not to stop refresh, so a hung read must not freeze Today: skip at most two
  // ticks while the newest read is out, read again on the third." Only the timer waits: anything else that calls
  // `reload`, a synced write among them, reads as before.
  useEffect(() => {
    const id = setInterval(() => {
      if (newestOut.current && ticksSkipped.current < 2) { ticksSkipped.current += 1; return; }
      reload();
    }, 60_000);
    return () => clearInterval(id);
  }, [reload]);

  // Subscribe to queue state for sync dots & detect when items synced (then reload).
  // A newly failed completion may be the server's instruction-review hold (C65): read the reviews again so the flag
  // shows what the server said.
  useEffect(() => {
    let lastSyncedCount = 0;
    let lastFailed = null;   // the first snapshot sets the baseline, so failures already queued at mount reload nothing
    return subscribeSyncState((q) => {
      const map = {};
      let synced = 0;
      const { failed, taskIds } = newlyRefused(q, lastFailed);
      if (taskIds.size) {
        reloadReviews();
        // A record the server just refused is no longer shown as done: the task returns to its own group with its
        // failed state (and any instruction-review flag). Only at the refusal, so a later attempt shows as before.
        setOptimistic((prev) => withoutRefused(prev, taskIds));
        setOptimisticOutcome((prev) => withoutRefused(prev, taskIds));
      }
      lastFailed = failed;
      for (const item of q) {
        if (item.state === "synced") { synced += 1; continue; }
        const ids = item.kind === "bulk" ? (item.task_ids || []) : [item.task_id];
        for (const tid of ids) {
          if (item.state === "held") map[tid] = "held";
          else if (item.state === "failed" && map[tid] !== "held") map[tid] = "failed";
          else if (item.state === "syncing" && !["failed", "held"].includes(map[tid])) map[tid] = "syncing";
          else if (!map[tid]) map[tid] = "queued";
        }
      }
      setQueueState(map);
      if (synced > lastSyncedCount) {
        lastSyncedCount = synced;
        reload();
      }
    });
  }, [reload, reloadReviews]);

  const syncStateForTask = useCallback((id) => queueState[id], [queueState]);

  // Persist filter selection so phone-lock / app-remount doesn't blow it away.
  useEffect(() => {
    try {
      if (filter) sessionStorage.setItem("equine_today_filter", filter);
      else sessionStorage.removeItem("equine_today_filter");
    } catch { /* ignore storage quota / disabled */ }
  }, [filter]);

  // Bulk: select / deselect an entire group's worth of visible tasks at once.
  // Shaves 6–8 taps off a typical turnout round (OPERATIONAL_SIMULATION §3.1).
  const selectGroup = useCallback((_groupKey, items, makeSelected) => {
    setSelected((prev) => {
      const next = new Set(prev);
      items.forEach((t) => {
        if (makeSelected) next.add(t.id);
        else next.delete(t.id);
      });
      return next;
    });
  }, []);

  // A partial shows no status of its own until the read: with outcomes on, it leaves the task open.
  const applyOptimistic = (taskId, status, outcome) => {
    if (!status) return;
    setOptimistic((s) => ({ ...s, [taskId]: status }));
    setOptimisticOutcome((s) => ({ ...s, [taskId]: outcome }));
  };
  // The words of a saved record: a completion says so as before; any other outcome names itself.
  const savedWords = (outcome) => (outcome === "done" ? "completion saved for synchronization"
    : `recorded as ${labelOf(outcome)}, saved for synchronization`);

  const onComplete = async (task, options = {}) => {
    if (scope.locked || submissions.current.has(task.id)) return false;
    const outcome = options.outcome || "done";
    // FF-21-R004: only an outcome that says the care was done waits for the feed instructions to be reviewed.
    if(completes(outcome)&&!feedReady(task)){toast.error("Review the current feed instructions before recording completion.");return false;}
    if(instructionReviews.isHeld(task, outcome)){toast.error(instructionReviews.message([task], horses));return false;}
    submissions.current.add(task.id); const current = scope.capture();
    try {
      // Held before asking, so a second tap while the answer is awaited makes no second record.
      if (task.category === "medication" && await dosesLeftToMedications()) { toast.error(DOSE_ON_MEDICATIONS); return false; }
      if (!current()) return false;
      if (["turnout_out", "turnout_in"].includes(task.category) && getPendingForTask(task.id).length) { toast.error("Check this turnout’s saved outcome before making another record."); return false; }
      await enqueueComplete(task.id, { ...options, outcome, ...(isTurnout(task) ? { turnout: true } : {}) });
      if (!current()) return false;
      if (!isTurnout(task)) applyOptimistic(task.id, optimisticStatus(outcome), outcome);
      toast.success(`${task.title}: ${instructionReviews.unchecked ? UNCHECKED_ONE : savedWords(outcome)}`, { duration: 2200 });
      return true;
    } catch { if (current()) toast.error("The completion could not be saved. Keep this page open and try again."); return false; }
    finally { submissions.current.delete(task.id); }
  };

  // FF-21-R004: Not Done and Refused say why in the worker's own words; nothing here writes a reason for them.
  const onSkip = async (task, { refused = false, reason = "" } = {}) => {
    if (scope.locked || submissions.current.has(task.id)) return false;
    const why = String(reason || "").trim();
    if (!why) { toast.error("Say why this task was not done."); return false; }
    submissions.current.add(task.id); const current = scope.capture();
    try {
      // C58: a dose not given says why in the person's own words, on the Medications screen.
      if (task.category === "medication" && await dosesLeftToMedications()) { toast.error(DOSE_ON_MEDICATIONS); return false; }
      if (!current()) return false;
      if (["turnout_out", "turnout_in"].includes(task.category) && getPendingForTask(task.id).length) { toast.error("Check this turnout’s saved outcome before making another record."); return false; }
      const outcome = refused ? "refused" : "skipped";
      await enqueueSkip(task.id, { refused, reason: why, ...(isTurnout(task) ? { turnout: true } : {}) });
      if (!current()) return false;
      if (!isTurnout(task)) applyOptimistic(task.id, "skipped", outcome);
      toast(`${task.title}: ${savedWords(outcome)}`, { duration: 2200 });
      return true;
    } catch { if (current()) toast.error("The skip could not be saved. Keep this page open and try again."); return false; }
    finally { submissions.current.delete(task.id); }
  };

  const toggleSelect = (id) => {
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  // FF-21-R005: a row in bulk reads as a rehab session with limits in force (its form asks what was done on its own).
  const observedRehab = (task) => task.category === "rehab" && Boolean(task.current_limits);
  const onBulkChoice = useCallback((id, choice) => setBulkChoices((prev) => ({ ...prev, [id]: choice })), []);
  const endBulk = () => { setSelected(new Set()); setBulkChoices({}); setBulkMode(false); };

  const doBulkComplete = async () => {
    if (selected.size === 0 || scope.locked) return;
    const ids = Array.from(selected); if (ids.some(id => submissions.current.has(id))) return;
    const chosen=GROUP_ORDER.flatMap(key=>data.groups[key]||[]).filter(task=>ids.includes(task.id));
    // FF-21-R005: every row says its own outcome, with a reason where one is asked; nothing is sent until all do (C5).
    const rows=chosen.map(task=>({task,choice:bulkChoices[task.id]||emptyChoice()}));
    if(rows.some(({task,choice})=>!outcomeReady(task,choice,false))){toast.error("Choose an outcome for each selected task, with a reason where one is asked.");return;}
    const doing=rows.filter(({choice})=>completes(choice.outcome)).map(({task})=>task);
    if(doing.some(task=>!feedReady(task))){toast.error("Review the current feed instructions for each selected feeding task first.");return;}
    const held=rows.filter(({task,choice})=>instructionReviews.isHeld(task,choice.outcome)).map(({task})=>task);
    if(held.length){toast.error(instructionReviews.message(held, horses));return;}
    // FF-10-R007 slice 2: a rehab session with limits in force records what was done, so it is logged on its own.
    const observed=doing.filter(observedRehab);
    if(observed.length){toast.error(`Log ${observed.map(task=>{const names=(task.linked_horse_ids||[]).map(id=>horses[id]?.name).filter(Boolean);return `${task.title||"the rehab session"}${names.length?` (${names.join(", ")})`:""}`;}).join(", ")} ${observed.length===1?"on its own":"one at a time"}, so what was done is recorded.`);return;}
    ids.forEach(id => submissions.current.add(id)); const current = scope.capture();
    try {
      if(chosen.some(task=>task.category==="medication")&&await dosesLeftToMedications()){toast.error(DOSE_ON_MEDICATIONS);return;}
      if (!current()) return;
      const turnoutRows = chosen.filter(isTurnout);
      if (turnoutRows.some(task => getPendingForTask(task.id).length)) throw new Error("Review the existing turnout outcome first");
      await enqueueBulkComplete(rows.map(({task,choice})=>({ task_id: task.id, outcome: choice.outcome, reason: reasonOf(choice) })),
        { shared_note: "Recorded in bulk on Today", turnout_task_ids: turnoutRows.map(task => task.id) });
      if (!current()) return;
      rows.filter(({task})=>!isTurnout(task)).forEach(({task,choice}) => applyOptimistic(task.id, optimisticStatus(choice.outcome), choice.outcome));
      const allDone = rows.every(({choice})=>choice.outcome==="done");
      toast.success(`${ids.length} ${allDone ? "completions" : "outcomes"} ${instructionReviews.unchecked ? UNCHECKED_MANY : "saved for synchronization"}`, { duration: 2200 });
      endBulk();
    } catch (failure) { if (current()) toast.error(failure?.partialQueueSave ? failure.message : "The selected outcomes could not be saved. Your selection is still here."); }
    finally { ids.forEach(id => submissions.current.delete(id)); }
  };

  const grouped = useMemo(() => {
    if (!data) return null;
    const out = {};
    for (const key of GROUP_ORDER) out[key] = [];
    const seenIds = new Set();
    for (const key of GROUP_ORDER) {
      for (const t of data.groups[key] || []) {
        if (seenIds.has(t.id)) continue;
        seenIds.add(t.id);
        const override = optimistic[t.id];
        const mergedStatus = override || t.status;
        const merged = { ...t, status: mergedStatus, ...(override ? { recorded_outcome: optimisticOutcome[t.id] } : {}) };
        if (filter && merged.category !== filter) continue;
        if (override === "completed" || override === "skipped") {
          out.completed_today.push(merged);
        } else {
          out[key].push(merged);
        }
      }
    }
    return out;
  }, [data, optimistic, optimisticOutcome, filter]);

  const totalActionable = grouped
    ? (grouped.overdue_critical.length + grouped.due_now.length
       + grouped.upcoming_next_4h.length + grouped.later_today.length)
    : 0;

  const categoriesPresent = useMemo(() => {
    if (!data) return [];
    const set = new Set();
    for (const key of GROUP_ORDER) (data.groups[key] || []).forEach((t) => set.add(t.category));
    return Array.from(set);
  }, [data]);
  const selectedRows = data ? GROUP_ORDER.flatMap(key=>data.groups[key]||[]).filter(task=>selected.has(task.id)) : [];
  const selectedFeedHeld = selectedRows.some(task=>completes(bulkChoices[task.id]?.outcome)&&!feedReady(task));
  // FF-21-R005: Record All waits until every selected row has its outcome (and its reason where one is asked).
  const bulkUnchosen = selectedRows.filter(task=>!outcomeReady(task,bulkChoices[task.id]||emptyChoice(),false)).length;
  // The founder, 24 Dec 2026: "Rest Done" may fill Done, but never into a medication dose row or a task an urgent
  // unreviewed change holds; it says how many rows it fills, and each filled row shows Done before Record All. It only
  // fills rows nobody has chosen for, and never a rehab session with limits, which bulk refuses as Done; Record All
  // still sends, and still waits for a feed review.
  const restDoneRows = selectedRows.filter(task => !bulkChoices[task.id]?.outcome && task.category !== "medication"
    && !instructionReviews.isHeld(task, "done") && !observedRehab(task));
  const fillRestDone = () => setBulkChoices(prev => {
    const next = { ...prev };
    restDoneRows.forEach(task => { if (!next[task.id]?.outcome) next[task.id] = emptyChoice("done"); });
    return next;
  });
  // FF-21-R003 (the lead's ruling C, B22): Reassign only for the roles the route allows (require_barn_lead), and only
  // while this read says the move is governed. A missing or non-true field is off, as production has it today.
  const lead = isBarnLead(scope.user);
  const reassign = lead && data?.care_reassignment_enabled === true ? reassignForms : null;

  return (
    <div data-testid="today-page" className="pb-24 lg:pb-12 max-w-4xl mx-auto">
      <PageHeader
        eyebrow="Today"
        title="Today's Tasks"
        subtitle="One clean stream of what the barn needs, ordered by urgency. Swipe right to complete, left to skip, or enter bulk mode."
        action={
          <div className="flex items-center gap-2 flex-wrap justify-end">
            <SyncHeaderBadge />
            <LastSyncedBadge at={lastSyncedAt} onRefresh={reload} refreshing={loading} timezone={data?.timezone} />
          </div>
        }
      />

      <nav aria-label="Care task views" className="flex flex-wrap gap-2 mb-4">
        <CareHomeLink className="btn-secondary min-h-[44px] inline-flex items-center" />
        <Link to="/feed" className="btn-secondary min-h-[44px] inline-flex items-center">Feeding</Link>
        <Link to="/medications" className="btn-secondary min-h-[44px] inline-flex items-center">Medications</Link>
        <Link to="/turnout" className="btn-secondary min-h-[44px] inline-flex items-center">Turnout &amp; bring-in</Link>
        {/* FF-21-R007: the barn's care notice set-up, for the leads GET /care/notice-configuration answers. */}
        {lead && <Link to="/care/notices" className="btn-secondary min-h-[44px] inline-flex items-center" data-testid="today-care-notices-link">Care Notices</Link>}
      </nav>
      <OperationalResources user={scope.user} barnId={scope.barnId} locked={scope.locked} />
      <DayPlanCard />
      <ShiftChangesCard />

      {/* Filter / bulk toolbar — chips bumped to ≥44px tap-zone for one-handed mobile use */}
      <div className="sticky top-[64px] z-10 -mx-5 lg:mx-0 px-5 lg:px-0 py-3 mb-5 bg-equine-black/85 backdrop-blur-md border-b border-equine-hairline">
        <div className="flex items-center gap-2 overflow-x-auto scrollbar-luxe pb-1">
          <button
            data-testid="filter-chip-all"
            onClick={() => setFilter(null)}
            className={`shrink-0 px-4 py-2.5 min-h-[40px] rounded-full text-sm tracking-wide transition-colors border ${
              !filter ? "bg-equine-chosen text-white border-equine-chosen" : "bg-equine-card text-equine-inkMuted border-equine-hairline hover:border-equine-graphite"
            }`}
          >
            {/* FF-01-R006 (R006-1b): no count before the first answer, so never "All 0" for a day that was not read. */}
            {grouped ? <>All <span className="ml-1">{totalActionable}</span></> : "All: Unavailable"}
          </button>
          {categoriesPresent.map((cat) => {
            const m = CATEGORY_META[cat] || CATEGORY_META.custom;
            const Icon = m.icon;
            return (
              <button
                key={cat}
                data-testid={`filter-chip-${cat}`}
                onClick={() => setFilter(filter === cat ? null : cat)}
                className={`shrink-0 inline-flex items-center gap-1.5 px-4 py-2.5 min-h-[40px] rounded-full text-sm tracking-wide transition-colors border ${
                  filter === cat ? "bg-equine-chosen text-white border-equine-chosen" : "bg-equine-card text-equine-inkMuted border-equine-hairline hover:border-equine-graphite"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{m.label}</span>
              </button>
            );
          })}
          <div className="ml-auto pl-2 flex items-center gap-2">
            <button
              data-testid="bulk-mode-toggle"
              onClick={() => { setBulkMode((v) => !v); setSelected(new Set()); setBulkChoices({}); }}
              className={`shrink-0 inline-flex items-center gap-1.5 px-4 py-2.5 min-h-[40px] rounded-full text-sm tracking-wide border transition-colors ${
                bulkMode ? "bg-equine-lavender text-equine-navy border-equine-lilac" : "bg-equine-card text-equine-inkMuted border-equine-hairline hover:border-equine-graphite"
              }`}
            >
              <Layers className="w-3.5 h-3.5" />
              {bulkMode ? "Exit bulk" : "Bulk"}
            </button>
          </div>
        </div>
      </div>

      <PendingWrites kinds={["daily_check", "daily_check_amend", "incident", "medication_log"]} testid="today-pending-writes" />
      {/* FF-01-R006 (R006-1b): each card says when it read, on the barn's clock: the zone this page's own read named. */}
      {/* Each card in its own boundary: one that cannot draw its answer says so, and the others still render. */}
      {/* These cards read once. A 401 removes them, and a 404 with a readable sibling can correct the sign-in
          message while the cards stay off the page. */}
      {!cardsHidden && (
        <>
          <WidgetBoundary name="SyncConflictsCard" what="Held writes" testid="sync-conflicts-boundary">
            <SyncConflictsCard timezone={data?.timezone} />
          </WidgetBoundary>
          {/* G1 WS-E (ES-FEAT-TASKS-013): tasks scheduled over a conflict, with the reason */}
          <WidgetBoundary name="ScheduleConflictsCard" what="Schedule conflicts" testid="schedule-conflicts-boundary">
            <ScheduleConflictsCard className="mb-6" timezone={data?.timezone} />
          </WidgetBoundary>
          <WidgetBoundary name="RehabReviewItems" what="Rehab sessions over their limits" testid="rehab-review-items-boundary">
            <RehabReviewItems className="mb-6" timezone={data?.timezone} />
          </WidgetBoundary>
          <WidgetBoundary name="DocumentReviewQueue" what="Documents to review" testid="document-review-queue-boundary">
            <DocumentReviewQueue className="mb-6" timezone={data?.timezone} />
          </WidgetBoundary>
          {/* FF-29-R005 PR 1 (COMMS_FEATURES=manager_pulse): barn management's pulse of current exceptions. It reads
              once, like the cards above, so a 401 removes it too. It is mounted only while this page's latest answered
              read says the pulse is on (the lead, #1701 comment 7667143793), so with the switch off, or before that read
              answers, no pulse read is sent and nothing is drawn. A card already up when a refresh fails stays as it
              was; Today's refreshes read it no more. The card itself draws only for barn management. It reads again on
              its own when the window regains focus, and when Care below acknowledges a miss (careVersion). */}
          {pulseOn && (
            <WidgetBoundary name="ManagerPulse" what="Manager Pulse" testid="manager-pulse-boundary">
              <ManagerPulse className="mb-6" timezone={data?.timezone} careVersion={careVersion} />
            </WidgetBoundary>
          )}
        </>
      )}
      {/* G1 WS-E: missed care to acknowledge, horses on stall rest */}
      {/* FF-29-R005 PR 1: the address as the router has it, so a link to /today?missId= followed within the app opens the
          acknowledge form at once (window.location changed under the router, but nothing re-read it until the next refresh). */}
      <CareWatch recoveryMissId={new URLSearchParams(location.search).get("missId")} onAcknowledged={careChanged} />
      <LegacyNotesReview />
      {/* FF-01-R006 (R006-1b), the lead (23 Nov 2026): a held-instruction check that could not run is said, with Try
          again. Completion still goes ahead: the server enforces the hold. */}
      <HeldInstructionsCheck reviews={instructionReviews} />
      {/* FF-01-R006 (R006-1b): a failed refresh keeps the tasks, marked; a failed or refused first read says so. */}
      {data && readFailed === "failed" && !listOut && (
        <ReadProblem kind="failed" stale what="Today's tasks" testid="today-tasks" onRetry={reload} retrying={loading} />
      )}

      {loading && !data && !readFailed ? (
        <div className="grid place-items-center py-24 text-equine-inkMuted text-sm">
          Composing today…
        </div>
      ) : !data && readFailed === "signedOut" ? (
        <SignInAgain testid="today-tasks" />
      ) : !data && readFailed ? (
        <ReadProblem kind={readFailed} what="Today's tasks" testid="today-tasks" onRetry={reload} retrying={loading} />
      ) : grouped ? (
        // FF-01-R006 (R006-1b): a task this list cannot draw shows the list's failed-read state, never a blank page.
        // Try again reads the day again; the list comes back with a new answer, never the one that threw.
        <WidgetBoundary name="Today's task list" what="Today's tasks" testid="today-tasks-boundary"
          onRetry={reload} retrying={loading} resetKey={data} onCaught={listCaught}>
          {GROUP_ORDER.map((k) => (
            <TodayGroup
              key={k}
              groupKey={k}
              items={grouped[k]}
              horses={horses}
              onComplete={onComplete}
              onSkip={onSkip}
              onSelectToggle={toggleSelect}
              selectedSet={selected}
              bulkMode={bulkMode}
              bulkChoices={bulkChoices}
              onBulkChoice={onBulkChoice}
              syncStateForTask={syncStateForTask}
              onSelectGroup={selectGroup}
              onFeedReviewChange={reportFeedReview}
              instructionReviews={instructionReviews.byHorse}
              reassign={reassign}
              timezone={data?.timezone}
              localDate={data?.local_date}
            />
          ))}
          {!totalActionable && (
            <Empty>
              <Sparkles className="w-7 h-7 text-equine-lilac mx-auto mb-2.5" />
              <div className="text-[15px] text-equine-ink mb-1">All caught up.</div>
              <div className="text-sm text-equine-inkMuted">Every horse, every task — handled.</div>
            </Empty>
          )}
        </WidgetBoundary>
      ) : null}

      {/* Bulk action bar */}
      {bulkMode && selected.size > 0 && (
        <div
          data-testid="bulk-action-bar"
          className="pointer-events-none fixed inset-x-0 bottom-[calc(5rem_+_env(safe-area-inset-bottom))] lg:bottom-5 z-30 flex justify-center px-4"
        >
          {/* Centred by the row, not a transform, which the fade would replace while it runs; below lg it sits above the
              shell's mobile navigation. */}
          <div className="pointer-events-auto bg-equine-chosen text-white shadow-2xl rounded-full pl-5 pr-2 py-2 flex items-center gap-3 animate-fade-in">
          <span className="text-sm">{selected.size} selected</span>
          {bulkUnchosen > 0 && <span className="text-sm" data-testid="bulk-unchosen">{bulkUnchosen} still {bulkUnchosen === 1 ? "needs" : "need"} an outcome</span>}
          {selectedFeedHeld && <span className="text-sm">Review selected feed instructions first.</span>}
          {restDoneRows.length > 0 && (
            <button
              type="button"
              data-testid="bulk-rest-done"
              onClick={fillRestDone}
              aria-label={`Rest Done (${restDoneRows.length}): fills ${restDoneRows.length} ${restDoneRows.length === 1 ? "row" : "rows"} with Done`}
              title="Fills Done into the selected rows with no outcome yet. Medication doses and held tasks stay yours to choose."
              className="text-sm text-white underline underline-offset-2 px-2"
            >
              Rest Done ({restDoneRows.length})
            </button>
          )}
          <button
            onClick={() => { setSelected(new Set()); setBulkChoices({}); }}
            className="text-sm text-white underline underline-offset-2 px-2"
          >
            Clear
          </button>
          <Button
            data-testid="bulk-complete-confirm"
            onClick={doBulkComplete}
            disabled={Boolean(selectedFeedHeld) || bulkUnchosen > 0}
            className="rounded-full bg-equine-lavender text-equine-navy hover:bg-white"
          >
            <Check className="w-4 h-4 mr-1.5" strokeWidth={2.5} /> Record All
          </Button>
          </div>
        </div>
      )}
    </div>
  );
}
