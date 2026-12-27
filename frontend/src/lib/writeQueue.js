/**
 * writeQueue — the one queued-retry engine for field writes (WS-D4,
 * FD-2026-09-20-06: never silently lost, never silently duplicated).
 *
 * An item carries method, path, body, kind and meta. The body always carries
 * `client_write_id` (the idempotency key the server stores) and `queued_at`
 * (when it left the device), so a retry after a lost response returns the
 * original record and a late arrival can be audited. Items live in
 * localStorage until synced, held or dismissed; the queue is bound to the
 * authenticated person and facility. No sensitive body lives longer than its item.
 *
 * States shown to the person: queued, syncing, synced, failed (a 4xx other
 * than 408/429: the item stays with its reason until dismissed, never
 * silently dropped), held (the server answered 202 with a sync conflict:
 * nothing duplicated, a staff member reviews it).
 *
 * Authority is always the server's current answer (FF-39-R005). A cached
 * capability never authorizes a send: every attempt carries the current
 * session and the server rechecks it. A 403 is a refusal by the current
 * owning rule and is never retried, automatically or in bulk. A 401 means the
 * session ended; the same person may retry explicitly after signing in again.
 * #1587 PR 5b: the Terms hold's 403 (lib/termsHold.js) is not a refusal of the work. The server answers it before
 * the route runs, so nothing was saved; the item waits on the retry ladder with that reason, and agreeing makes it
 * due at once (resumeAfterTermsHold).
 * Only an eligible item is retried, from its own row or by "Retry now"
 * for every eligible item (FF-39-R007/R008).
 *
 * taskSync.js is an adapter over this engine, so task completion and the
 * D4 field writes share one queue, one retry ladder and one header badge.
 *
 * A single task completion or skip is stored encrypted under a key only the
 * server holds (taskCompletionProtection.js), and so is a daily check or its
 * amendment (FF-39-R003: a key per horse and person; the row's label is inside
 * the ciphertext too). Each is cut to its route's own fields first; a field the
 * route does not take refuses the save rather than being left out unsaid. After a reload, a sign-in or a
 * return to the app this device fetches that key again before it can send the
 * item. Until then the item is locked, and why is kept in memory only
 * (`locks`), never in storage: a key request the server refuses (a final 4xx),
 * or a stored copy the key cannot read, shows the item as failed with its
 * reason, a Retry and a Dismiss, and is not asked again unless the person
 * retries. No answer (a key request is given up after ten seconds), 401, 408,
 * 429 or a 5xx leaves it waiting with its reason, asked again on the retry
 * ladder; once it has waited longer than the whole ladder the person may
 * dismiss it. Nothing is sent while locked. That the person confirmed an aged
 * outcome is kept in memory too, so nothing in storage can stand in for it.
 */
import { api } from "./api";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";
import { TaskCompletionProtection, barnQueueKind, minimalBody, protectedKind, protectedTaskAction, storedDailyCheckIds,
  unsavedFor, UNSAVED_TASK } from "./taskCompletionProtection";
import { TERMS_HOLD_REFUSAL, TERMS_HOLD_WAITING, isTermsHoldRefusal } from "./termsHold";

const MAX_TASK_AGE = 14 * 24 * 60 * 60 * 1000;

export const QUEUE_KEY = "equine_write_queue_v1";

export const RETRY_DELAYS = [1000, 5000, 15000, 60000, 5 * 60000, 30 * 60000];
const RETRY_CYCLE = RETRY_DELAYS.reduce((sum, delay) => sum + delay, 0);
export const SYNCED_TTL_MS = 60_000;
// FF-39-R003: medication_log is not taken as a new entry: nothing in the app queues it, and it has no key. One an
// older app stored is still listed, sent and dismissed as before.
export const WRITE_KINDS = Object.freeze([
  "task_complete", "task_skip", "task_bulk_complete", "daily_check", "daily_check_amend", "incident",
]);

const subscribers = new Set();
let storage = () => (typeof window !== "undefined" ? window.localStorage : null);
let currentContext = null;
// One person in one barn: their keys and decrypted outcomes (memory only), and
// per item id why a stored outcome is still locked on this device.
// `waits` is when each first failed to open, `confirmed` which attempt of an aged outcome the person
// approved, and `prefetch` what the key request for a listed task last answered. None of it is stored.
const openContext = (userId, barnId) => ({userId, barnId, protection: new TaskCompletionProtection(userId, barnId),
  locks: new Map(), waits: new Map(), confirmed: new Map(), prefetch: new Map()});
const contextKey = (context) => context ? `${QUEUE_KEY}:${encodeURIComponent(context.userId)}:${encodeURIComponent(context.barnId)}` : null;
export const setWriteQueueContext = (user) => {
  const barnId = user?.barn_id || user?.primary_barn_id;
  const next = user?.id && barnId ? { userId: user.id, barnId } : null;
  if (contextKey(next) !== contextKey(currentContext)) {
    currentContext?.protection.close();
    currentContext = next && openContext(next.userId, next.barnId);
  }
  subscribers.forEach((fn) => { try { fn(load()); } catch { /* isolated observer */ } });
};
const sameContext = (a, b) => a === b;
registerRecoveryLifecycle({seal: async () => {
  if (currentContext) {
    const {userId, barnId} = currentContext;
    currentContext.protection.close();
    currentContext = openContext(userId, barnId);
    notify();
  }
}});

// Prepare one key per displayed task while the authorized list is online.
// A cold offline tab cannot manufacture a replacement for the server's key.
export const prepareTaskCompletions = async tasks => {
  const context = currentContext;
  if (!context) return;
  // A key that got no answer is asked for again on the same ladder as a send, not at every
  // refresh of the list. One the server refused is not prefetched again: a save still asks.
  const due = id => { const seen = context.prefetch.get(id); return !seen || (!seen.refused && Date.now() >= seen.retryAt); };
  const pending = [...new Set(tasks.filter(task => task?.id && !["completed", "skipped", "cancelled"].includes(task.status)).map(task => task.id))].filter(due);
  async function prepare() {
    while (pending.length && context === currentContext) {
      const id = pending.shift();
      try { await context.protection.key(id); }
      catch (error) { context.prefetch.set(id, keyFailure(context.prefetch.get(id), error)); /* submission reports unsaved if still unavailable */ }
    }
  }
  await Promise.all(Array.from({length: Math.min(3, pending.length)}, prepare));
};

// A mixed Today selection includes protected singles. Establish every key
// before its ordinary bulk component can be committed in the active scope.
// FF-39-R003: the daily-check form asks for its horse's key while it is open online, so a check recorded after the
// connection drops can still be stored encrypted. One that gets no key is asked for again by the save itself.
// FF-39-R003: a screen that queues a barn's incident reports or bulk completions asks for that key while it can.
export const prepareQueueKey = async kind => {
  const context = currentContext;
  if (!context || !barnQueueKind(kind)) return;
  try { await context.protection.keyFor(kind, context.barnId); } catch { /* the save reports not saved if still unavailable */ }
};

export const prepareDailyCheckKey = async horseId => {
  const context = currentContext;
  if (!context || !horseId) return;
  try { await context.protection.keyFor("daily_check", horseId); } catch { /* the save reports not saved if still unavailable */ }
};

// Every key a selection needs is fetched before any of it is queued, so a missing key queues none of it: each listed
// task's, and for the rest of the selection (`bulk`) the barn's bulk-completion key (FF-39-R003).
export const withCompletionKeys = async (ids, submit, { bulk = false } = {}) => {
  const context = currentContext;
  if (!context) throw new Error(UNSAVED_TASK);
  await Promise.all([...ids.map(id => context.protection.key(id)),
    ...(bulk ? [context.protection.keyFor("task_bulk_complete", context.barnId)] : [])]);
  if (context !== currentContext) throw new Error(UNSAVED_TASK);
  return submit();
};

export const newClientWriteId = () =>
  (typeof crypto !== "undefined" && crypto.randomUUID)
    ? crypto.randomUUID()
    : `cw-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// ── storage ────────────────────────────────────────────────────────────────
// Each command is an immutable, independently acknowledged storage write.
// No shared-array read/modify/write can erase another tab's enqueue. Status
// events are separate; a receipt or dismissal wins over any late failure.
// Legacy unbound arrays are retained but never guessed into an active account.
const recordPrefix = (context) => contextKey(context) ? `${contextKey(context)}:records:` : null;
const records = (context = currentContext) => {
  const prefix = recordPrefix(context);
  if (!prefix) return [];
  const target = storage();
  if (!target) throw new Error("Device storage is unavailable. Keep this form open.");
  const keys = [];
  for (let index = 0; index < target.length; index += 1) {
    const key = target.key(index);
    if (key?.startsWith(prefix)) keys.push(key);
  }
  return keys.flatMap((key) => {
    const raw = target.getItem(key);
    if (raw === null) return [];
    const value = JSON.parse(raw);
    if (!value || !["command", "event", "dismiss"].includes(value.type) || typeof value.id !== "string") throw new Error("The saved work queue needs recovery. Keep this form open.");
    return [{ key, ...value }];
  });
};
const canonical = (value) => {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") return Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonical(value[key])]));
  return value;
};
export const isTurnoutCommand = item => Boolean(item.body?.turnout_source_version || item.meta?.turnout);
const COMMAND_FIELDS = ["id", "kind", "enqueuedAt", "method", "path", "body", "meta", "protectedBody", "sealedAfter"];
// FF-39-R003: an app version from before encrypted daily checks cannot open one. It sends one without its route and
// records the refusal, or an unanswered try, as the entry's status. So for an encrypted entry of a kind other than a
// single task (which every version opens), a status counts only if it was recorded before the entry was sealed
// (`sealedAfter`, when an older version's readable copy was sealed in place) or by a version that can open the entry
// (`openedCopy`). The mark is on the status record itself, beside its change: an older version carries every field of
// the latest change into the status it writes, and writes nothing else.
const OPENED_COPY = "openedCopy";
const openedOnlyStatus = item => Boolean(item?.protectedBody) && !protectedTaskAction(item.kind);
const countsFor = (item, row) => !openedOnlyStatus(item) || row[OPENED_COPY] === true
  || (Number.isFinite(item.sealedAfter) && row.order <= item.sealedAfter);
const commandSignature = (item) => {
  if (item.protectedBody && !item.body) return JSON.stringify(item.protectedBody);
  const { queued_at: _queued, ...body } = item.body;
  return JSON.stringify(canonical({ kind: item.kind, method: item.method, path: item.path, body }));
};
export const load = (context = currentContext) => {
  const rows = records(context);
  const dismissed = new Set(rows.filter((r) => r.type === "dismiss").map((r) => r.id));
  const grouped = new Map();
  rows.filter((r) => r.type === "command" && !dismissed.has(r.id)).forEach((r) => {
    if (!grouped.has(r.id)) grouped.set(r.id, []);
    grouped.get(r.id).push(context.protection.view(r.item));
  });
  return [...grouped.entries()].map(([id, commands]) => {
    const item = commands[0];
    const events = rows.filter((r) => r.type === "event" && r.id === id && countsFor(item, r))
      .sort((a, b) => a.order - b.order || a.eventId.localeCompare(b.eventId));
    // A known server receipt must never be downgraded by a competing tab's
    // timeout. Held conflicts also stay visible until explicitly dismissed.
    const synced = events.filter((r) => r.change.state === "synced").pop();
    const heldIndex = events.map(r => r.change.state).lastIndexOf("held");
    // Only an explicit exact-receipt 404 may reopen this narrow lane for a
    // manual retry. A later uncertain attempt holds it again. Other held
    // conflicts retain the existing terminal behavior across tabs.
    const missingIndex = isTurnoutCommand(item)
      ? events.map(r => r.change.state === "failed" && r.change.turnoutReceiptMissing === true).lastIndexOf(true) : -1;
    const held = heldIndex >= 0 && missingIndex <= heldIndex ? events[heldIndex] : null;
    // A status record reports progress only. Which command this is, when it was
    // recorded and what is sent where come from the command record alone (for an
    // encrypted outcome those are bound into its ciphertext), so a status record
    // cannot change the 14-day check, the route or the content.
    const change = { ...(synced || held || events[events.length - 1])?.change };
    COMMAND_FIELDS.forEach((field) => { delete change[field]; });
    const result = { ...item, ...change };
    // Nor can anything stored confirm an aged outcome: the person's confirmation is in memory.
    const confirmed = context.confirmed.get(id) === (result.attempts || 0) + 1;
    // A lock counts only while a copy is in fact still closed (or still unencrypted).
    const closed = protectedKind(item.kind) && commands.some((command) => !command.body || !command.protectedBody);
    const lock = closed ? context.locks.get(id) : undefined;
    const locked = lock ? { [lock.refused ? "keyRefused" : "keyWait"]: true, keyStatus: lock.status,
      // Waiting longer than the whole retry ladder: the person may give it up (the row then offers Dismiss).
      ...(!lock.refused && Date.now() - context.waits.get(id) > RETRY_CYCLE ? { keyOverdue: true } : {}) } : null;
    if (new Set(commands.map(commandSignature)).size > 1) return { ...result, state: "held", error: "Separate inputs use this submission id. Review the retained copies before continuing.", commandCopies: commands, ...locked };
    const sendable = ["queued", "syncing"].includes(result.state);
    // A confirmation counts once the outcome can be opened: while it is locked the
    // item keeps its "too old" row, with Confirm and Dismiss, and is not stranded.
    if (protectedKind(result.kind) && (sendable
        || (result.state === "failed" && isRetryEligible(result))) && Date.now() - Date.parse(result.enqueuedAt) > MAX_TASK_AGE
        && (!confirmed || locked)) {
      return {...result, state: "failed", tooOld: true, ...locked};
    }
    if (locked && sendable) return { ...result, ...locked, ...(lock.refused ? { state: "failed" } : {}) };
    if (locked && result.state === "held") return { ...result, ...locked };
    return result;
  }).sort((a, b) => a.enqueuedAt.localeCompare(b.enqueuedAt));
};
const notify = (context = currentContext) => {
  if (sameContext(context, currentContext)) subscribers.forEach((fn) => { try { fn(load(context)); } catch { /* isolated observer */ } });
};
let eventOrder = 0;
const append = (value, context = currentContext) => {
  const prefix = recordPrefix(context);
  const target = storage();
  if (!prefix || !target) throw new Error("A current account and device storage are required to preserve this submission.");
  const eventId = newClientWriteId();
  eventOrder = Math.max(eventOrder, Date.now(), ...records(context).map((row) => row.order || 0)) + 1;
  const record = { ...value, eventId, order: eventOrder };
  const key = `${prefix}${eventId}`;
  const serialized = JSON.stringify(record);
  target.setItem(key, serialized);
  if (target.getItem(key) !== serialized) throw new Error("Your submission could not be preserved on this device. Keep the form open.");
  notify(context);
};
const retire = (id, context = currentContext) => {
  // A small marker survives body cleanup so an old response cannot resurrect
  // explicitly dismissed work. No domain payload is kept in this marker.
  append({ type: "dismiss", id }, context);
  const target = storage();
  records(context).filter((r) => r.id === id && r.type !== "dismiss").forEach((r) => {
    if (r.item?.protectedBody) context.protection.forget(r.item);
    target.removeItem(r.key);
  });
  notify(context);
};
export const subscribe = (fn) => {
  subscribers.add(fn);
  try { fn(load()); } catch { fn([]); }
  return () => subscribers.delete(fn);
};

// ── attempt ────────────────────────────────────────────────────────────────
const isNonRetryableStatus = (status) =>
  Boolean(status && status >= 400 && status < 500 && status !== 408 && status !== 429);
const SESSION_ENDED = 401;
const AUTHORITY_DENIED = 403;

const scheduleRetry = (item) => {
  const idx = Math.min(item.attempts - 1, RETRY_DELAYS.length - 1);
  item.nextAttemptAt = Date.now() + RETRY_DELAYS[idx];
  item.state = "queued";
};

const detailText = (detail) => {
  if (!detail) return null;
  if (typeof detail === "string") return detail;
  return detail.message || detail.code || JSON.stringify(detail);
};

const bulkRefusals = (item, data) => {
  const accepted = new Set((Array.isArray(data.results) ? data.results : []).filter((row) => row?.ok === true).map((row) => row.task_id));
  return (item.body?.items || []).filter((entry) => !accepted.has(entry.task_id)).map((entry) => ({
    task_id: entry.task_id, error: (data.results || []).find((row) => row?.task_id === entry.task_id)?.error,
  }));
};

// What a status of an encrypted entry keeps: no path, and since a server error may quote input, its outcome/status
// and safe UI wording; for a batch's refused tasks, their count (FF-39-R003). The Terms hold's own sentence is kept:
// it quotes nothing, and an older app's refusal by the hold is known by it.
const keptStatus = ({ path: _path, method: _method, ...change }, item) => {
  if (change.error && change.state !== "held" && !change.termsHold && change.error !== TERMS_HOLD_REFUSAL) change.error = change.partial
    && Array.isArray(change.failedTaskIds) && Array.isArray(item.body?.items)
    ? `${change.failedTaskIds.length} of ${item.body.items.length} tasks were not saved.`
    : change.errorStatus ? `The server returned HTTP ${change.errorStatus}.` : "Waiting for a connection.";
  if (change.result?.differences) change.result = {existing_id: change.result.existing_id};
  return change;
};

const saveAttempt = (item, context, { explicitRetry = false } = {}) => {
  const current = load(context).find((entry) => entry.id === item.id);
  if (!current || current.state === "synced" || (current.state === "held" && item.state !== "synced")) return false;
  // A recorded refusal or rejection (perhaps from another tab) is final:
  // only a saved receipt or the person's explicit retry may replace it.
  if (current.state === "failed" && !current.tooOld && item.state !== "synced" && !explicitRetry) return false;
  const { body: _body, meta: _meta, protectedBody: _cipher, commandCopies: _copies, tooOld: _aged, sealedAfter: _sealed,
    keyRefused: _refused, keyWait: _waiting, keyStatus: _keyStatus, keyOverdue: _overdue, ...status } = item;
  const change = item.protectedBody ? keptStatus(status, item) : status;
  const opened = openedOnlyStatus(item) && protectedKind(item.kind) ? {[OPENED_COPY]: true} : {};
  append({ type: "event", id: item.id, change, ...opened }, context);
  return true;
};

// Resolves true when a closed copy was decrypted into memory by this call.
async function prepareStoredTask(id, context) {
  const target = storage();
  let opened = false;
  for (const record of records(context).filter(row => row.type === "command" && row.id === id)) {
    let item = record.item;
    const spec = protectedKind(item.kind);
    if (!spec) continue;
    if (item.protectedBody) {
      if (await context.protection.unlock(item)) opened = true;
    } else {
      // Historical, already accepted inputs may predate today's producer schema.
      // Seal the *original* body and replace only this immutable command record.
      // An incident report or bulk completion stored before FF-39-R003 names no barn: it is this queue's own.
      if (barnQueueKind(item.kind)) item = {...item, meta: {...item.meta, barn_id: context.barnId}};
      // A daily check stored before FF-39-R003 names its check in its path alone.
      else if (!protectedTaskAction(item.kind)) {
        const ids = storedDailyCheckIds(item);
        item = ids && ids.horse_id === item.meta?.horse_id ? {...item, meta: {...item.meta, ...ids}} : null;
      }
      // This device's own check of the record turned it down: no key can change that.
      if (!item || !item.meta?.[spec.subject] || item.path !== spec.path(item) || item.body?.[spec.id] !== id
          || (item.method || "post") !== spec.method) {
        throw Object.assign(new Error(UNSAVED_TASK), { unreadable: true });
      }
      const sealed = await context.protection.seal(item);
      if (currentContext !== context || target.getItem(record.key) == null) return;
      // The statuses its older version already recorded keep counting; later ones count only if this version wrote them.
      if (openedOnlyStatus(sealed)) sealed.sealedAfter = Math.max(0, ...records(context).map(row => row.order || 0));
      const {key, ...original} = record;
      const serialized = JSON.stringify({...original, item: sealed});
      target.setItem(key, serialized);
      if (target.getItem(key) !== serialized) throw new Error(UNSAVED_TASK);
      // What its older version recorded about it may quote the server's words: it keeps what this version keeps.
      for (const { key: statusKey, ...status } of records(context).filter(row => row.type === "event" && row.id === id)) {
        const change = keptStatus(status.change || {}, item);
        if (JSON.stringify(change) !== JSON.stringify(status.change || {})) target.setItem(statusKey, JSON.stringify({...status, change}));
      }
    }
  }
  return opened;
}

// What one failed key request leaves in memory: whether that answer is final, and when to ask again.
// A key request the Terms hold refused (#1587 PR 5b) is a wait, not a refusal: agreeing asks again at once.
const keyFailure = (seen, error) => {
  const termsHold = Boolean(error?.termsHold);
  const status = termsHold ? null : error?.keyStatus || null;
  const failures = (seen?.failures || 0) + 1;
  return {
    refused: Boolean(error?.unreadable) || (isNonRetryableStatus(status) && status !== SESSION_ENDED),
    status, failures, retryAt: Date.now() + RETRY_DELAYS[Math.min(failures - 1, RETRY_DELAYS.length - 1)], termsHold,
  };
};

// Open one stored outcome: fetch its key and decrypt it into memory, or encrypt in
// place a command stored before outcomes were encrypted. Why it failed is kept in
// `locks` so the row can say so and the server is not asked on every pass. Only
// the person's own retry (`explicit`) asks again before the ladder allows it.
async function openStored(id, context, { explicit = false } = {}) {
  const seen = context.locks.get(id);
  if (seen && !explicit && (seen.refused || Date.now() < seen.retryAt)) return false;
  let opened;
  try {
    opened = await prepareStoredTask(id, context);
  } catch (error) {
    if (!sameContext(context, currentContext)) return false;
    if (!context.waits.has(id)) context.waits.set(id, Date.now());
    context.locks.set(id, keyFailure(seen, error));
    notify(context);
    return false;
  }
  if (!sameContext(context, currentContext)) return false;
  // The outcome can be read again, or its lock is gone: a screen that shows it as
  // locked gets the new list. A held outcome is not saved again, so nothing else would tell it.
  if (context.locks.delete(id) || opened) notify(context);
  return true;
}

const attemptItem = async (item, context) => {
  if (!sameContext(context, currentContext)) return false;
  // An entry a newer version stored encrypted, of a kind this one cannot open, is left for that version to send.
  if (item.protectedBody && !protectedKind(item.kind)) return false;
  if (protectedKind(item.kind) && (!item.body || !item.protectedBody || item.commandCopies)) {
    if (!await openStored(item.id, context)) return false;
  }
  // The pass's snapshot can be stale: another tab may have settled this item.
  const latest = load(context).find((entry) => entry.id === item.id);
  if (!latest || ["synced", "failed", "held"].includes(latest.state)) return false;
  Object.assign(item, latest);
  if (item.nextAttemptAt && Date.now() < item.nextAttemptAt) return false;
  item.state = "syncing";
  item.termsHold = false;
  item.attempts = (item.attempts || 0) + 1;
  if (!saveAttempt(item, context) || !sameContext(context, currentContext)) return false;
  try {
    const method = (item.method || "post").toLowerCase();
    const res = await api[method](item.path, item.body, { _expectedUser: context.userId, _expectedBarn: context.barnId, _queued: true, headers: { "X-Active-Barn": context.barnId } });
    const data = res?.data || {};
    if (isTurnoutCommand(item)) {
      const receipt = data.submission_receipt || data.completion;
      const applied = !receipt?.voided && receipt?.client_completion_id === item.body.client_completion_id && data.task?.client_completion_id === item.body.client_completion_id;
      const duplicate = !item.body.turnout_source_version && data.duplicate_note_appended && receipt?.voided && receipt?.voided_reason === "duplicate_concurrent_completion"
        && receipt?.client_completion_id === item.body.client_completion_id && receipt?.turnout_duplicate_of === data.completion?.id && data.task?.client_completion_id === data.completion?.client_completion_id;
      if (res?.status !== 200 || !["completed", "skipped"].includes(data.task?.status) || (!applied && !duplicate)) throw new Error("The original turnout application was not confirmed by its exact response.");
    }
    if (res?.status === 202 && data.conflict) {
      item.state = "held";
      item.conflictId = data.sync_conflict_id || null;
      item.error = null;
      item.result = { existing_id: data.existing_id, differences: data.differences || [], kind: data.kind };
    } else if (item.kind === "task_bulk_complete" && bulkRefusals(item, data).length) {
      // A batch answers 200 with per-task results. Accepted tasks are saved
      // on the server; refused ones stay itemized instead of reading "Saved".
      const refused = bulkRefusals(item, data);
      item.state = "failed";
      item.partial = true;
      item.errorStatus = res?.status || null;
      item.failedTaskIds = refused.map((row) => row.task_id);
      item.result = { items: (data.results || []).map((row) => ({ task_id: row?.task_id, ok: row?.ok === true, deduped: Boolean(row?.deduped) })) };
      item.error = `${refused.length} of ${item.body.items.length} tasks were not saved: ${detailText(refused[0].error) || "no result was returned"}`;
    } else {
      item.state = "synced";
      item.syncedAt = new Date().toISOString();
      item.result = { id: protectedTaskAction(item.kind) ? data.completion?.id || data.id : data.id, duplicate: Boolean(data.duplicate || data.deduped),
                      possible_duplicate_conflict_id: data.possible_duplicate_conflict_id || null };
    }
  } catch (err) {
    const status = err?.response?.status;
    if (isTermsHoldRefusal(err)) {
      // Held until the person agrees to the Terms (#1587 PR 5b): refused before the route ran, so it stays queued.
      scheduleRetry(item);
      item.termsHold = true;
      item.error = TERMS_HOLD_WAITING;
    } else if (isTurnoutCommand(item) && (!status || status >= 500 || status === 408)) {
      item.state = "held";
      item.error = "The original turnout outcome needs confirmation. Check its saved receipt before retrying.";
      item.errorStatus = status || null;
    } else if (isNonRetryableStatus(status)) {
      item.state = "failed";
      item.error = detailText(err?.response?.data?.detail) || `HTTP ${status}`;
      item.errorStatus = status;
      item.authorityDenied = status === AUTHORITY_DENIED;
      item.turnoutReceiptMissing = false;
      // An earlier attempt whose reply never arrived may have been saved
      // before this answer, so the item never claims nothing was saved.
      item.outcomeUnknown = Boolean(item.unconfirmedAttempt);
    } else {
      scheduleRetry(item);
      item.error = err?.message || "network";
      item.unconfirmedAttempt = true;
    }
  }
  saveAttempt(item, context);
  return true;
};

const purgeOldSynced = (q) => {
  const cutoff = Date.now() - SYNCED_TTL_MS;
  return q.filter((x) => !(x.state === "synced" && x.syncedAt && new Date(x.syncedAt).getTime() < cutoff));
};

let processing = false;
export const processQueue = async () => {
  if (processing || !currentContext) return;
  const context = currentContext;
  processing = true;
  try {
    let progressed = true;
    while (progressed && sameContext(context, currentContext)) {
      progressed = false;
      const q = load(context);
      if (q.some(item => item.tooOld)) notify(context);
      for (const item of q) {
        if (await attemptItem(item, context)) progressed = true;
      }
      const latest = load(context);
      const retained = new Set(purgeOldSynced(latest).map((item) => item.id));
      latest.filter((item) => !retained.has(item.id)).forEach((item) => retire(item.id, context));
    }
  } finally { processing = false; }
};

if (typeof window !== "undefined") {
  setInterval(() => { processQueue().catch(() => {}); }, 4000);
  window.addEventListener("online", () => {
    // The connection is back: ask at once for the keys that got no answer.
    currentContext?.locks.forEach((lock) => { if (!lock.refused) lock.retryAt = 0; });
    currentContext?.prefetch.forEach((seen) => { if (!seen.refused) seen.retryAt = 0; });
    processQueue().catch(() => {});
  });
  window.addEventListener("storage", (event) => {
    if (event.key?.startsWith(recordPrefix(currentContext))) { notify(); processQueue().catch(() => {}); }
  });
}

// A command this device's queue already finished with: synced and then purged, or dismissed. Its marker keeps no
// outcome, so whether it was recorded is the server's to say (the daily check's held-save exit, #1700). Unreadable
// storage answers false here; Record Check then meets the queue's own refusal of that storage.
export const SUBMISSION_RETIRED = "submission_retired";
export const retired = (id) => {
  try { return Boolean(id) && records().some((r) => r.id === id && r.type === "dismiss"); } catch { return false; }
};

// ── public API ─────────────────────────────────────────────────────────────
/**
 * enqueue(kind, {method, path, body, meta}) → item id. `client_write_id` and
 * `queued_at` are stamped onto the body unless the caller already set the id.
 */
export const enqueue = (kind, { method = "post", path, body = {}, meta: given = {} }) => {
  // FF-39-R003: every kind the queue takes is stored encrypted. One without its row in the protection table is refused,
  // never stored readable.
  if (!WRITE_KINDS.includes(kind) || !protectedKind(kind)) throw new Error(`writeQueue: unknown kind ${kind}`);
  // FF-39-R003: a barn's queue (an incident report, a bulk completion) is keyed by the barn this queue belongs to.
  const meta = barnQueueKind(kind) ? { ...given, barn_id: currentContext?.barnId } : given;
  const client_write_id = body.client_write_id || body.client_completion_id || newClientWriteId();
  const stamped = kind.startsWith("task_")
    ? body
    : { ...body, client_write_id, queued_at: body.queued_at || new Date().toISOString() };
  const item = {
    id: client_write_id, kind, method, path, body: stamped, meta,
    state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(), error: null,
  };
  const context = currentContext;
  if (!context) return Promise.reject(new Error(unsavedFor(kind)));
  // Encrypt/commit in capture order. A slower per-task key must not let a
  // subsequent click send first. One failed save never blocks the next.
  // Each kind that was not saved says so in its own words (FF-39-R003).
  const saved = (context.committing || Promise.resolve()).then(() => enqueueProtectedTask(item, context))
    .catch(error => { if (error?.message === UNSAVED_TASK) error.message = unsavedFor(kind); throw error; });
  context.committing = saved.catch(() => {});
  return saved;
};

// The two refusals a form can act on. A daily check stored encrypted (FF-39-R003) keeps them, code and words,
// so the drawer still offers its held-check exit for a command the queue already finished with.
const differentInput = () => new Error("This submission id is already attached to different input. Review the pending item.");
const retiredSubmission = () => Object.assign(new Error("This submission was already completed or dismissed. Review its "
  + "recorded outcome before making a new command."), { code: SUBMISSION_RETIRED });

async function enqueueProtectedTask(item, context) {
  const spec = protectedKind(item.kind);
  if (context !== currentContext || !item.meta[spec.subject] || item.path !== spec.path(item)
      || item.method !== spec.method || item.body[spec.id] !== item.id) throw new Error(UNSAVED_TASK);
  // A daily check the queue already finished with is named so before any key is asked for: offline, too.
  if (!protectedTaskAction(item.kind) && records().some(row => row.id === item.id && row.type === "dismiss")) {
    throw retiredSubmission();
  }
  item.body = minimalBody(item);
  const envelope = await context.protection.seal(item);
  if (currentContext !== context) throw new Error(UNSAVED_TASK);
  if (load().some(entry => entry.id === item.id)) await prepareStoredTask(item.id, context);
  if (currentContext !== context) throw new Error(UNSAVED_TASK);
  const existing = load().find(entry => entry.id === item.id);
  const task = protectedTaskAction(item.kind);
  if (existing) {
    if (existing.commandCopies || commandSignature(existing) !== commandSignature(item)) {
      throw task ? new Error("Different input already uses this submission id. Keep the form open.") : differentInput();
    }
    return existing.id;
  }
  if (records().some(row => row.id === item.id && row.type === "dismiss")) {
    throw task ? new Error("This submission was already dismissed.") : retiredSubmission();
  }
  try { append({type: "command", id: item.id, item: envelope}, context); }
  catch { throw new Error(UNSAVED_TASK); }
  processQueue().catch(() => {});
  return item.id;
}

// An uncertain source-bound turnout write is never automatically replayed.
// This explicit read can confirm the original command or enable its existing
// manual retry only after the server reports no matching receipt.
export const reconcileTurnout = async id => {
  const context = currentContext;
  let item = load(context).find(row => row.id === id);
  if (item?.protectedBody && !item.body) {
    if (!await openStored(id, context, { explicit: true })) return false;
    item = load(context).find(row => row.id === id);
  }
  if (!context || !isTurnoutCommand(item || {}) || item.commandCopies || !["task_complete", "task_skip"].includes(item.kind)) return false;
  // Only an unconfirmed outcome is checked. A refusal or rejected input is
  // final, and a missing receipt for it must not reopen a retry.
  if (item.state !== "held" && !(item.state === "failed" && item.turnoutReceiptMissing === true && item.errorStatus === 404)) return false;
  try {
    const { data } = await api.get(`/tasks/${encodeURIComponent(item.meta.task_id)}/completion-receipts/${encodeURIComponent(item.body.client_completion_id)}`, { _expectedUser: context.userId, _expectedBarn: context.barnId });
    if (!sameContext(context, currentContext)) return false;
    const duplicate = !item.body.turnout_source_version && data?.state === "duplicate_recorded" && data?.completion?.voided && data?.completion?.voided_reason === "duplicate_concurrent_completion";
    if ((data?.state !== "recorded" || data?.completion?.voided) && !duplicate) throw new Error("The original outcome remains held for review.");
    if (data?.completion?.client_completion_id !== item.body.client_completion_id) throw new Error("A different command receipt cannot confirm this action.");
    append({ type: "event", id, change: { state: "synced", syncedAt: new Date().toISOString(), error: null, result: { id: data.completion.id } } }, context);
    return true;
  } catch (error) {
    if (!sameContext(context, currentContext)) return false;
    const missing = error?.response?.status === 404;
    append({ type: "event", id, change: { state: missing ? "failed" : "held", turnoutReceiptMissing: missing, error: missing ? "No matching turnout receipt was found. Review the original record before an explicit retry." : "The original turnout outcome remains unconfirmed. Check its saved receipt again.", errorStatus: error?.response?.status || null } }, context);
    return false;
  }
};

export const getPending = (predicate = () => true) =>
  load().filter((x) => x.state !== "synced" && predicate(x));

export const getQueueSummary = () => {
  const q = load();
  return {
    pending: q.filter((x) => x.state === "queued" || x.state === "syncing").length,
    failed: q.filter((x) => x.state === "failed").length,
    held: q.filter((x) => x.state === "held").length,
    total: q.length,
  };
};

/**
 * An item may be retried when another attempt can change the answer: one
 * waiting on the transport ladder (sent now), one whose session ended (the
 * server re-evaluates it under the current session), or the explicit turnout
 * lane after its exact receipt was reported missing. A refusal by current
 * authority and any other rejected input stay put until dismissed.
 *
 * A stored outcome whose key the server refused for a reason other than current
 * access (403) may also be retried: the retry asks for the key again and sends
 * nothing unless the server releases it, and the outcome itself is then judged
 * by its own route as usual.
 */
// An app or tab older than #1587 PR 5b stored the Terms hold's 403 as a refusal, with the hold's exact words. The hold
// answers before the route runs, so nothing was saved: it may be retried, and agreeing sends it (resumeAfterTermsHold).
// (A task outcome stored encrypted kept only the status, so it can't be told apart and stays a refusal.)
const refusedByAnOlderTermsHold = (item) =>
  item?.state === "failed" && item.errorStatus === AUTHORITY_DENIED && item.error === TERMS_HOLD_REFUSAL;

// An entry a newer version stored encrypted, of a kind this one cannot open, is not this version's to send.
export const isRetryEligible = (item) => Boolean(item) && !item.commandCopies && !item.tooOld
  && !(item.protectedBody && !protectedKind(item.kind)) && (
  item.state === "queued"
  || refusedByAnOlderTermsHold(item)
  || (item.keyRefused && item.keyStatus !== AUTHORITY_DENIED && ["failed", "held"].includes(item.state))
  || (item.state === "failed" && !item.authorityDenied
      && ((item.turnoutReceiptMissing === true && item.errorStatus === 404) || item.errorStatus === SESSION_ENDED)));

const requeue = (item) => {
  // The person asked: fetch a locked outcome's key again now. A refused key is
  // memory-only state over the stored item: a held one stays held, and one that
  // was waiting to be sent is due at once, with its attempt count unchanged.
  if (currentContext.locks.delete(item.id)) notify();
  if (item.keyRefused) return item.state === "held" || saveAttempt({ ...item, state: "queued", nextAttemptAt: 0 }, currentContext, { explicitRetry: true });
  if (item.state === "failed") { item.attempts = 0; item.error = null; item.errorStatus = null; }
  item.state = "queued"; item.nextAttemptAt = 0;
  return saveAttempt(item, currentContext, { explicitRetry: true });
};

export const retryItem = (id) => {
  const item = load().find((entry) => entry.id === id);
  if (!isRetryEligible(item) || !requeue(item)) return false;
  processQueue().catch(() => {});
  return true;
};

// A person approves one attempt on this exact aged command. A later
// uncertain failure still carries its original identity and needs review again.
export const confirmAgedCompletion = id => {
  const item = load().find(entry => entry.id === id);
  // A key the server refused is not asked for again by a confirmation: that outcome can only be dismissed.
  if (!item?.tooOld || item.commandCopies || item.keyRefused) return false;
  currentContext.confirmed.set(id, (item.attempts || 0) + 1);
  currentContext.locks.delete(id);   // the person asked: fetch a locked outcome's key again now
  if (!saveAttempt({...item, state: "queued", nextAttemptAt: 0}, currentContext, {explicitRetry: true})) return false;
  processQueue().catch(() => {});
  return true;
};

/**
 * The person agreed to the Terms (#1587 PR 5b): what the hold refused is due now, not on the ladder, a stored
 * outcome whose key request the hold refused asks for its key again now, and what an older app stored as refused by
 * the hold is sent again.
 */
export const resumeAfterTermsHold = () => {
  const context = currentContext;
  if (!context) return;
  const unlocked = new Set();
  context.locks.forEach((lock, id) => { if (lock.termsHold) { context.locks.delete(id); unlocked.add(id); } });
  load(context).filter((item) => item.state === "queued" && (item.termsHold || unlocked.has(item.id)))
    .forEach((item) => saveAttempt({ ...item, nextAttemptAt: 0 }, context));
  load(context).filter((item) => !item.commandCopies && !item.tooOld && refusedByAnOlderTermsHold(item))
    .forEach((item) => saveAttempt({ ...item, state: "queued", nextAttemptAt: 0, error: null, errorStatus: null,
      authorityDenied: false }, context, { explicitRetry: true }));
  processQueue().catch(() => {});
};

export const retryFailed = () => {
  load().filter(isRetryEligible).forEach(requeue);
  processQueue().catch(() => {});
};

/** A failed or held item leaves the queue only by an explicit dismissal. */
export const dismiss = (id) => retire(id);

export const clearSynced = () => load().filter((item) => item.state === "synced").forEach((item) => retire(item.id));

/** Explicit clearing is scoped to this person/facility; sign-out only seals context. */
export const clearAll = () => { if (currentContext) load().forEach((item) => retire(item.id)); };

export const stateLabel = (state) => ({
  queued: "Waiting to sync", syncing: "Sending", synced: "Saved to EquineSync",
  failed: "Needs attention", held: "Needs review",
}[state] || state);

// test seam
export const __setStorageForTests = (fn) => { storage = fn; };

export const __queueStorageKeyForTests = () => recordPrefix(currentContext);
export const __setNextAttemptForTests = (id, nextAttemptAt) => { const item = load().find((r) => r.id === id); if (item) saveAttempt({ ...item, nextAttemptAt }, currentContext); };
