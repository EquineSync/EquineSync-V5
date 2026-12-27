import {api} from "./api";
import {decryptDraft, encryptDraft, importDraftKey} from "./protectedDraftJournal";
import {isTermsHoldRefusal} from "./termsHold";

const ADAPTER = "care_editor_task_completion_queue";
// FF-39-R003: the key a queued daily check or amendment is stored under, one per horse and person.
const DAILY_CHECK_ADAPTER = "care_editor_daily_check_queue";
// FF-39-R003: the keys a queued incident report and bulk completion are stored under, one per barn and person each.
const INCIDENT_ADAPTER = "care_editor_incident_queue";
const BULK_ADAPTER = "care_editor_bulk_completion_queue";
const SOURCE = "everyday-editor:v1";
export const UNSAVED_TASK = "This task outcome was not saved. Keep the form open and try again.";
export const UNSAVED_DAILY_CHECK = "This daily check was not saved. Keep the form open and try again.";
export const UNSAVED_INCIDENT = "This incident report was not saved and is not kept on this device. Keep the form open and try again.";
// A bulk completion is made on Today, which says this when one is not saved, and keeps the selection (FF-39-R003).
export const UNSAVED_TASKS = "The selected completions could not be saved. Your selection is still here.";
const protectedActions = new Map([
  ["task_complete", {path: "complete", purpose: "queued_task_completion"}],
  ["task_skip", {path: "skip", purpose: "queued_task_skip"}],
]);
export const protectedTaskAction = kind => protectedActions.get(kind);
const checkPath = item => `/horse-ledger/${item.meta.horse_id}/daily-checks`;
// FF-39-R003: every kind the queue stores encrypted. `subject` names the meta field the key is asked for by, `ids` the
// meta kept readable beside the ciphertext (identifiers only: what was entered, and the row's label, are inside it),
// `id` the body field that must equal the queue item's id, `path` and `method` where it may be sent, and `bound` the
// readable ids, other than the key's subject, that name where it goes: they are bound into the ciphertext.
const protectedKinds = new Map([
  ...[...protectedActions].map(([kind, action]) => [kind, {adapter: ADAPTER, purpose: action.purpose, subject: "task_id",
    ids: ["task_id"], id: "client_completion_id", method: "post", path: item => `/tasks/${item.meta.task_id}/${action.path}`,
    unsaved: UNSAVED_TASK}]),
  ["daily_check", {adapter: DAILY_CHECK_ADAPTER, purpose: "queued_daily_check", subject: "horse_id", ids: ["horse_id"],
    id: "client_write_id", method: "post", path: checkPath, unsaved: UNSAVED_DAILY_CHECK, label: true}],
  ["daily_check_amend", {adapter: DAILY_CHECK_ADAPTER, purpose: "queued_daily_check_amendment", subject: "horse_id",
    ids: ["horse_id", "check_id"], bound: ["check_id"], id: "client_write_id", method: "patch",
    path: item => `${checkPath(item)}/${item.meta.check_id}`, unsaved: UNSAVED_DAILY_CHECK, label: true}],
  // A barn's queue: its subject is the barn the queue belongs to (writeQueue stamps it), never anything entered.
  ["incident", {adapter: INCIDENT_ADAPTER, purpose: "queued_incident_report", subject: "barn_id", ids: ["barn_id"],
    id: "client_write_id", method: "post", path: () => "/incidents", unsaved: UNSAVED_INCIDENT, label: true}],
  ["task_bulk_complete", {adapter: BULK_ADAPTER, purpose: "queued_bulk_completion", subject: "barn_id",
    ids: ["barn_id", "task_ids"], bound: ["task_ids"], id: "client_completion_id", method: "post",
    path: () => "/tasks/bulk-complete", unsaved: UNSAVED_TASKS}],
]);
export const barnQueueKind = kind => protectedKinds.get(kind)?.subject === "barn_id";
export const protectedKind = kind => protectedKinds.get(kind);
export const unsavedFor = kind => protectedKind(kind)?.unsaved || UNSAVED_TASK;
// A daily check stored before the queue encrypted it names its horse and check in its path alone.
export const storedDailyCheckIds = item => {
  const match = /^\/horse-ledger\/([^/]+)\/daily-checks(?:\/([^/]+))?$/.exec(item.path || "");
  if (!match || Boolean(match[2]) !== (item.kind === "daily_check_amend")) return null;
  return match[2] ? {horse_id: match[1], check_id: match[2]} : {horse_id: match[1]};
};
const commandAAD = (binding, item) => {
  const spec = protectedKind(item.kind);
  return {...binding, ...Object.fromEntries((spec.bound || []).map(field => [field, item.meta[field]])),
    purpose: spec.purpose, command_id: item.id, queued_at: item.enqueuedAt};
};
// How long one key request may take. A connection that is up but passes nothing
// would otherwise hold every later save, and the whole queue, until the browser gives up.
const KEY_REQUEST_LIMIT = 10000;
let keyRequestLimit = KEY_REQUEST_LIMIT;
export const __setKeyRequestLimitForTests = (ms = KEY_REQUEST_LIMIT) => { keyRequestLimit = ms; };
// "Not saved", with why when the caller can use it: `keyStatus` is the HTTP status the
// server answered the key request with (null when no answer came), and `unreadable`
// marks a stored copy the right key cannot read, so asking again cannot help.
const unavailable = (why = {}) => Object.assign(new Error(UNSAVED_TASK), {keyStatus: null, ...why});

// Only the current browser producers' command fields belong in a new entry.
// Free text is a value inside ciphertext. Unknown nested objects are never copied.
function pick(object, fields) {
  return Object.fromEntries(fields.filter(field => Object.hasOwn(object || {}, field)).map(field => [field, object[field]]));
}
function scalars(object, fields) {
  const result = pick(object, fields);
  if (Object.values(result).some(value => value !== null && !["string", "number", "boolean"].includes(typeof value))) {
    throw unavailable();
  }
  return result;
}
// What a person entered is kept whole or the save is refused: a field this build
// does not know is never left out of the stored and sent outcome without a word.
function known(object, fields) {
  if (Object.keys(object || {}).some(field => !fields.includes(field))) throw unavailable();
}
function entered(object, fields, nested = []) {
  known(object, [...fields, ...nested]);
  return scalars(object, fields);
}
export function minimalTaskBody(body, taskId, kind) {
  if (kind === "task_skip") {
    return entered(body, ["client_completion_id", "completed_at", "refused", "reason", "notes", "turnout_source_version"]);
  }
  const result = entered(body, ["client_completion_id", "completed_at", "outcome", "notes", "turnout_source_version"],
    ["payload_actual", "media_ids", "evidence_attachments"]);
  if (body.payload_actual !== undefined) {
    const actual = body.payload_actual;
    const kept = entered(actual, ["amount", "reason", "determination", "action_taken"],
      ["observed", "limits_version", "horse_results", "manager_contact"]);
    if (actual.observed) kept.observed = entered(actual.observed, ["minutes", "surface", "notes"]);
    if (actual.limits_version) {
      if (Object.values(actual.limits_version).some(version => !Number.isSafeInteger(version))) throw unavailable();
      kept.limits_version = {...actual.limits_version};
    }
    // FF-09-R004: a horse held inside has its reason; the manager contacted directly is kept with the record.
    if (actual.horse_results) kept.horse_results = actual.horse_results.map(row => entered(row,
      ["horse_id", "moved", "gear_outcome", "held", "held_reason"]));
    if (actual.manager_contact) kept.manager_contact = entered(actual.manager_contact,
      ["method", "contacted_name", "contacted_at", "outcome"]);
    result.payload_actual = kept;
  }
  if (body.media_ids) {
    if (!body.media_ids.every(id => typeof id === "string")) throw unavailable();
    result.media_ids = [...body.media_ids];
  }
  if (body.evidence_attachments) result.evidence_attachments = body.evidence_attachments.map(reference => {
    const kept = scalars(reference, ["private_draft_id", "private_attachment_id", "label", "type"]);
    const path = `/api/recovery-files/${kept.private_draft_id}/${kept.private_attachment_id}/task_evidence/${taskId}`;
    if (kept.type !== "private_file" || reference.document_url !== path) throw unavailable();
    return {...kept, document_url: path, metadata: scalars(reference.metadata, ["mime_type", "byte_size", "sha256"])};
  });
  return result;
}

// FF-39-R003: the daily-check routes' own writable fields (routes/horse_ledger.py _CHECK_TOP_WRITABLE,
// _CHECK_PATCH_WRITABLE) and payload sections (_CHECK_PAYLOAD_SUBKEYS). Anything else refuses the save.
const CHECK_FIELDS = ["check_type", "status", "notes", "task_id", "checked_at", "client_write_id", "queued_at"];
const AMEND_FIELDS = ["status", "notes", "client_write_id", "queued_at", "base_amended_at"];
const CHECK_SECTIONS = {
  hay_net: ["nets_checked", "nets_refilled", "hay_net_id"], hay_access: ["free_choice_available", "exception"],
  water: ["bucket_ok", "automatic_waterer_ok", "refilled"], feed: ["given", "missed_reason", "amount_value", "amount_unit"],
  bedding: ["condition", "top_off_needed", "full_strip_needed"], general: ["observation"],
};
export function minimalDailyCheckBody(body, kind) {
  const result = entered(body, kind === "daily_check_amend" ? AMEND_FIELDS : CHECK_FIELDS, ["payload"]);
  if (body.payload !== undefined) {
    const payload = body.payload;
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw unavailable();
    result.payload = Object.fromEntries(Object.entries(payload).map(([section, values]) => {
      if (!Object.hasOwn(CHECK_SECTIONS, section) || !values || typeof values !== "object" || Array.isArray(values)) {
        throw unavailable();
      }
      return [section, entered(values, CHECK_SECTIONS[section])];
    }));
  }
  return result;
}
// FF-39-R003: the incident route's fields (routes/operations.py IncidentIn) and the two kinds' facts the Incidents
// screen sends; and the bulk route's (task_engine.py BulkCompleteBody) as the Today board sends them.
const INCIDENT_FIELDS = ["horse_id", "type", "title", "description", "severity", "occurred_at", "follow_up", "lesson_id",
  "client_write_id", "queued_at"];
const INCIDENT_FACTS = {medication_error: ["medication_name", "dose_given", "dose_expected", "route"],
  loose_horse: ["last_seen_location", "containment"]};
const BULK_ITEM_FIELDS = ["task_id", "client_completion_id", "completed_at", "outcome", "notes"];
// A field left empty is never sent (JSON leaves it out), so it is left out here too.
const defined = object => Object.fromEntries(Object.entries(object).filter(([, value]) => value !== undefined));
export function minimalIncidentBody(body) {
  const result = entered(defined(body || {}), INCIDENT_FIELDS, Object.keys(INCIDENT_FACTS));
  for (const [section, fields] of Object.entries(INCIDENT_FACTS)) {
    if (body[section] === undefined) continue;
    if (body[section] === null) { result[section] = null; continue; }
    if (typeof body[section] !== "object" || Array.isArray(body[section])) throw unavailable();
    result[section] = entered(defined(body[section]), fields);
  }
  return result;
}
export function minimalBulkBody(body, taskIds) {
  const result = entered(defined(body || {}), ["client_completion_id", "shared_note"], ["items"]);
  if (!Array.isArray(body.items) || !Array.isArray(taskIds) || !body.items.length || body.items.length !== taskIds.length) {
    throw unavailable();
  }
  result.items = body.items.map((row, index) => {
    if (!row || typeof row !== "object" || Array.isArray(row) || row.task_id !== taskIds[index]) throw unavailable();
    return entered(defined(row), BULK_ITEM_FIELDS);
  });
  return result;
}
export const minimalBody = item => (protectedTaskAction(item.kind) ? minimalTaskBody(item.body, item.meta.task_id, item.kind)
  : item.kind === "incident" ? minimalIncidentBody(item.body)
    : item.kind === "task_bulk_complete" ? minimalBulkBody(item.body, item.meta.task_ids)
      : minimalDailyCheckBody(item.body, item.kind));

export class TaskCompletionProtection {
  constructor(userId, barnId) {
    this.userId = userId;
    this.barnId = barnId;
    this.keys = new Map();
    this.plain = new Map();
    this.closed = false;
  }

  close() { this.closed = true; this.keys.clear(); this.plain.clear(); }

  // The key for a task by default; a daily check's horse with its adapter (FF-39-R003).
  async key(taskId, draftId, adapter = ADAPTER) {
    if (this.closed) throw unavailable();
    const cacheKey = JSON.stringify([adapter, taskId, draftId || null]);
    let request = this.keys.get(cacheKey);
    if (!request) {
      request = this.openKey(taskId, draftId, adapter);
      this.keys.set(cacheKey, request);
    }
    // Every caller gets the same answer, also one that joins a request already
    // in flight: the key, or "not saved" with the status the server gave.
    let confirmed;
    try { confirmed = await request; }
    catch (error) {
      if (this.keys.get(cacheKey) === request) this.keys.delete(cacheKey);
      // #1587 PR 5b: the Terms hold refused the request, not the key; lib/writeQueue.js waits for the person to agree.
      throw unavailable({keyStatus: error?.response?.status || null, termsHold: isTermsHoldRefusal(error)});
    }
    if (this.closed) throw unavailable();
    this.keys.set(JSON.stringify([adapter, taskId, confirmed.binding.draft_id]), request);
    return confirmed;
  }

  keyFor(kind, subject, draftId) { return this.key(subject, draftId, protectedKind(kind).adapter); }

  async openKey(taskId, draftId, adapter = ADAPTER) {
    const descriptor = {adapter, subject_id: taskId, record_id: null, source_version: SOURCE};
    // Past the limit the request is given up and counts as no answer. An answer that
    // still arrives after that is dropped, and the key in it is not kept.
    const stop = new AbortController();
    let givenUp = false;
    let timer;
    const request = Promise.resolve(api.post("/recovery-drafts/open", draftId ? {...descriptor, draft_id: draftId} : descriptor,
      {_expectedUser: this.userId, _expectedBarn: this.barnId, headers: {"X-Active-Barn": this.barnId}, signal: stop.signal}));
    request.then(late => { if (givenUp) delete late?.data?.key_b64; }, () => {});
    const limit = new Promise((_, reject) => {
      timer = setTimeout(() => { givenUp = true; stop.abort(); reject(unavailable()); }, keyRequestLimit);
    });
    let data;
    try { ({data} = await Promise.race([request, limit])); }
    finally { clearTimeout(timer); }
    try {
      const binding = data.binding;
      if (this.closed || !data.draft_id || binding?.draft_id !== data.draft_id || (draftId && draftId !== data.draft_id)
          || binding.schema_version !== 1 || binding.user_id !== this.userId || binding.barn_id !== this.barnId
          || Object.entries(descriptor).some(([field, value]) => binding[field] !== value)) throw unavailable();
      return {binding, key: await importDraftKey(data.key_b64)};
    } finally { delete data.key_b64; }
  }

  async seal(item) {
    const spec = protectedKind(item.kind);
    const {key, binding} = await this.keyFor(item.kind, item.meta[spec.subject]);
    const label = spec.label && typeof item.meta.label === "string" ? {label: item.meta.label} : {};
    const cipher = await encryptDraft(key, commandAAD(binding, item), 1, {body: item.body, turnout: Boolean(item.meta.turnout), ...label});
    if (this.closed) throw unavailable();
    const envelope = {kind: item.kind, id: item.id, enqueuedAt: item.enqueuedAt,
      meta: Object.fromEntries(spec.ids.map(field => [field, item.meta[field]])),
      protectedBody: {draft_id: binding.draft_id, revision: 1, ...cipher}, state: "queued", attempts: 0, nextAttemptAt: 0};
    this.remember(envelope, item.body, item.meta.turnout, label.label);
    return envelope;
  }

  remember(item, body, turnout, label) {
    const spec = protectedKind(item.kind);
    this.plain.set(this.cacheKey(item), {body, meta: {...item.meta, ...(turnout ? {turnout: true} : {}),
      ...(spec.label && typeof label === "string" ? {label} : {})}, method: spec.method, path: spec.path(item)});
  }

  cacheKey(item) {
    // A kind this version cannot open (a newer one stored it) has no subject here: it is kept, never read.
    return JSON.stringify([item.kind, item.id, item.enqueuedAt, item.meta?.[protectedKind(item.kind)?.subject], item.protectedBody]);
  }

  // What an encrypted outcome says, where it goes and how come from its decrypted
  // copy alone. Plain fields of those names in a stored record are not read.
  view(item) {
    if (!item.protectedBody) return item;
    const {body: _body, path: _path, method: _method, ...stored} = item;
    return {...stored, ...this.plain.get(this.cacheKey(item))};
  }

  forget(item) { this.plain.delete(this.cacheKey(item)); }

  // Resolves true when this call decrypted the copy, false when it was already open.
  async unlock(item) {
    if (this.plain.has(this.cacheKey(item))) return false;
    const envelope = item.protectedBody;
    const spec = protectedKind(item.kind);
    const {key, binding} = await this.keyFor(item.kind, item.meta[spec.subject], envelope.draft_id);
    let value;
    try { value = await decryptDraft(key, commandAAD(binding, item), envelope); }
    catch { throw unavailable({unreadable: true}); }
    if (this.closed || value.body?.[spec.id] !== item.id) throw unavailable();
    this.remember(item, value.body, value.turnout, value.label);
    return true;
  }
}
