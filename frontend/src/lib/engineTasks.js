/**
 * Shared hook + presenters for engine-backed task views.
 * Used by Feed.jsx, Medications.jsx, and any future category-specific page.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { prepareTaskCompletions } from "./writeQueue";
import { api } from "./api";
import { withMergedHorses } from "./ownerNeeded";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import {
  enqueueComplete, enqueueSkip, getPendingForTask, reconcileTurnoutForTask, subscribeSyncState,
} from "./taskSync";
import { toast } from "sonner";
import { newlyRefused, useInstructionReviewHold, withoutRefused } from "./instructionReviews";

// Map a sync-queue snapshot to `{ task_id: state }` and the count of synced items.
const summarizeQueue = (q) => {
  const map = {};
  let syncedCount = 0;
  for (const item of q) {
    if (item.state === "synced") { syncedCount += 1; continue; }
    const ids = item.kind === "bulk" ? (item.task_ids || []) : [item.task_id];
    for (const tid of ids) {
      if (item.state === "held") map[tid] = "held";
      else if (item.state === "failed" && map[tid] !== "held") map[tid] = "failed";
      else if (item.state === "syncing" && !["failed", "held"].includes(map[tid])) map[tid] = "syncing";
      else if (!map[tid]) map[tid] = "queued";
    }
  }
  return { map, syncedCount };
};

const todayBounds = () => {
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  const end = new Date(start);
  end.setDate(start.getDate() + 1);
  return { start: start.toISOString(), end: end.toISOString() };
};

/** Window into engine tasks for one or more categories on a given date. */
export const useEngineTasksToday = (categories, { confirmedOnly = false, withEarlierOpen = false, barnToday = false } = {}) => {
  const cats = useMemo(
    () => (Array.isArray(categories) ? categories : [categories]),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [Array.isArray(categories) ? categories.join(",") : categories],
  );

  const [tasks, setTasks] = useState([]);
  const [horses, setHorses] = useState({});
  const [optimistic, setOptimistic] = useState({});
  const [queueState, setQueueState] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [readError, setReadError] = useState(false);
  const [earlierError, setEarlierError] = useState(false);
  const submissions = useRef(new Set());
  const scope = useOperationalContext(() => {
    setTasks([]); setHorses({}); setOptimistic({}); setQueueState({});
    setError(""); setReadError(false); setEarlierError(false); setLoading(false); submissions.current.clear();
  });
  const { capture, requestConfig, locked } = scope;
  // FF-08-R005 / C65: the worker's open reviews of changed care instructions (empty where reviews are off), and the
  // same client hold Today applies. The server enforces it whatever this says.
  const reviews = useInstructionReviewHold(!locked);
  const reloadReviews = reviews.reload;

  const reload = useCallback(async () => {
    const current = capture(); if (!current()) return;
    setLoading(true);
    try {
      const { start, end } = barnToday ? {} : todayBounds();
      const dayQuery = barnToday ? "barn_today=true"
        : `start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`;
      const fetched = await Promise.all(
        cats.map((c) => api.get(`/tasks?category=${c}&${dayQuery}`, requestConfig)),
      );
      const merged = [];
      fetched.forEach((r) => merged.push(...(r.data.items || [])));
      let earlierFailed = false;
      if (withEarlierOpen) {
        // Still-open work from earlier days, as Today lists it (its overdue groups), so a late dose can be recorded here.
        // Its failure never hides today's list: it is said, and today's list stands.
        try {
          const today = await api.get("/tasks/today", requestConfig);
          const seen = new Set(merged.map((t) => t.id));
          Object.values(today?.data?.groups || {}).flat().forEach((t) => {
            if (t && cats.includes(t.category) && t.scheduled_at < start && !seen.has(t.id)) { merged.push(t); seen.add(t.id); }
          });
        } catch { earlierFailed = true; }
      }
      merged.sort((a, b) => a.scheduled_at.localeCompare(b.scheduled_at));
      if (!current()) return;
      const hr = await api.get("/horses", withMergedHorses(requestConfig));
      if (!current()) return;
      prepareTaskCompletions(merged);
      setTasks(merged); setError(""); setReadError(false); setEarlierError(earlierFailed);
      setOptimistic(previous => Object.fromEntries(Object.entries(previous).filter(([id, status]) => !merged.some(task => task.id === id && task.status === status))));
      const map = {};
      (hr.data || []).forEach((h) => { map[h.id] = h; });
      setHorses(map);
    } catch {
      if (current()) {
        setReadError(true);
        setError(`${confirmedOnly ? "Turnout" : "Care"} plan could not be refreshed. Displayed work may be out of date. Try again before recording a move.`);
      }
    } finally {
      if (current()) setLoading(false);
    }
  }, [cats, capture, requestConfig, confirmedOnly, withEarlierOpen, barnToday]);

  useEffect(() => { reload(); }, [reload]);

  // Listen for queue completions and refresh data when something syncs.
  useEffect(() => {
    const seen = new Set();
    let lastFailed = null;   // the first snapshot sets the baseline
    return subscribeSyncState((q) => {
      if (!capture()()) return;
      const { map, syncedCount } = summarizeQueue(q);
      setQueueState(map);
      // A record the server just refused (it may be the instruction-review hold) never reads as recorded: its
      // optimistic state goes, and the reviews are read again so the flag shows.
      const { failed, taskIds } = newlyRefused(q, lastFailed);
      lastFailed = failed;
      if (taskIds.size) {
        setOptimistic((previous) => withoutRefused(previous, taskIds));
        reloadReviews();
      }
      let newlySynced = false;
      if (syncedCount) q.filter(item => item.state === "synced").forEach(item => {
        const id = item.id || `${item.task_id}:${item.action}:${item.syncedAt || ""}`;
        if (!seen.has(id)) { seen.add(id); newlySynced = true; }
      });
      if (newlySynced) reload();
    });
  }, [reload, capture, reloadReviews]);

  const decoratedTasks = useMemo(() => {
    return tasks.map((t) => {
      const override = optimistic[t.id];
      return override && !confirmedOnly ? { ...t, status: override } : t;
    });
  }, [tasks, optimistic, confirmedOnly]);

  const submit = useCallback(async (task, opts, enqueue, status) => {
    const current = capture();
    if (!current() || submissions.current.has(task.id)) return false;
    submissions.current.add(task.id);
    try {
      // A record still on its way blocks another. One the server refused (failed) does not, except for turnout,
      // whose original outcome must be checked first: a refused record is not recorded, so the worker may record
      // the task again (after reviewing a changed instruction, say), as on Today.
      const turnout = task.category === "turnout_out" || task.category === "turnout_in";
      if (getPendingForTask(task.id).some(item => item.state !== "synced" && (turnout || item.state !== "failed"))) return false;
      const id = await enqueue(task.id, { ...opts, ...(task.category === "turnout_out" || task.category === "turnout_in" ? { turnout: true } : {}) });
      if (!current()) return false;
      if (!id) throw new Error("The record could not be saved on this device. Keep this form open.");
      setOptimistic(previous => ({ ...previous, [task.id]: status }));
      setError(""); return true;
    } catch (failure) {
      if (current()) setError(failure.message || "The record could not be saved. Keep this form open.");
      return false;
    } finally { submissions.current.delete(task.id); }
  }, [capture]);
  const { isHeld, message: holdMessage } = reviews;
  const complete = useCallback((task, opts = {}) => {
    if (isHeld(task, opts.outcome || "done")) {
      const text = holdMessage([task], horses);
      setError(text); toast.error(text);
      return Promise.resolve(false);
    }
    // A partial may leave the task open (CARE_TASK_OUTCOMES_ENABLED), so it waits for the server's status.
    return submit(task, opts, enqueueComplete, opts.outcome === "partial" ? null : "completed");
  }, [submit, isHeld, holdMessage, horses]);
  const skip = useCallback((task, opts = {}) => submit(task, opts, enqueueSkip, "skipped"), [submit]);

  const syncStateForTask = useCallback((id) => queueState[id] || (optimistic[id] && !tasks.some(task => task.id === id && task.status === optimistic[id]) ? "queued" : undefined), [queueState, optimistic, tasks]);

  return {
    tasks: decoratedTasks,
    horses,
    loading,
    error,
    readError,
    earlierError,
    locked,
    complete,
    skip,
    reload,
    syncStateForTask,
    checkTurnout: reconcileTurnoutForTask,
    instructionReviews: reviews.byHorse,
    instructionReviewCheck: locked ? null : reviews,
  };
};

export const horseLabel = (task, horses) => {
  const names = (task.linked_horse_ids || [])
    .map((id) => horses[id]?.name)
    .filter(Boolean);
  if (!names.length) return "All horses";
  if (names.length <= 2) return names.join(" · ");
  return `${names.slice(0, 2).join(" · ")} +${names.length - 2}`;
};

export const bucketByTimeOfDay = (tasks) => {
  const morning = [];
  const midday = [];
  const evening = [];
  for (const t of tasks) {
    const h = new Date(t.scheduled_at).getHours();
    if (h < 11) morning.push(t);
    else if (h < 15) midday.push(t);
    else evening.push(t);
  }
  return { morning, midday, evening };
};
