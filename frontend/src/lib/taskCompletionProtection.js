import {api} from "./api";
import {decryptDraft, encryptDraft, importDraftKey} from "./protectedDraftJournal";
import {isTermsHoldRefusal} from "./termsHold";

const ADAPTER = "care_editor_task_completion_queue";
const SOURCE = "everyday-editor:v1";
export const UNSAVED_TASK = "This task outcome was not saved. Keep the form open and try again.";
const protectedActions = new Map([
  ["task_complete", {path: "complete", purpose: "queued_task_completion"}],
  ["task_skip", {path: "skip", purpose: "queued_task_skip"}],
]);
export const protectedTaskAction = kind => protectedActions.get(kind);
const commandAAD = (binding, item) => ({
  ...binding, purpose: protectedTaskAction(item.kind).purpose, command_id: item.id, queued_at: item.enqueuedAt,
});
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
      ["method", "contacted_user_id", "contacted_name", "contacted_at", "outcome"]);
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

export class TaskCompletionProtection {
  constructor(userId, barnId) {
    this.userId = userId;
    this.barnId = barnId;
    this.keys = new Map();
    this.plain = new Map();
    this.closed = false;
  }

  close() { this.closed = true; this.keys.clear(); this.plain.clear(); }

  async key(taskId, draftId) {
    if (this.closed) throw unavailable();
    const cacheKey = JSON.stringify([taskId, draftId || null]);
    let request = this.keys.get(cacheKey);
    if (!request) {
      request = this.openKey(taskId, draftId);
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
    this.keys.set(JSON.stringify([taskId, confirmed.binding.draft_id]), request);
    return confirmed;
  }

  async openKey(taskId, draftId) {
    const descriptor = {adapter: ADAPTER, subject_id: taskId, record_id: null, source_version: SOURCE};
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
    const taskId = item.meta.task_id;
    const {key, binding} = await this.key(taskId);
    const cipher = await encryptDraft(key, commandAAD(binding, item), 1, {body: item.body, turnout: Boolean(item.meta.turnout)});
    if (this.closed) throw unavailable();
    const envelope = {kind: item.kind, id: item.id, enqueuedAt: item.enqueuedAt,
      meta: {task_id: taskId}, protectedBody: {draft_id: binding.draft_id, revision: 1, ...cipher},
      state: "queued", attempts: 0, nextAttemptAt: 0};
    this.remember(envelope, item.body, item.meta.turnout);
    return envelope;
  }

  remember(item, body, turnout) {
    this.plain.set(this.cacheKey(item), {body, meta: {...item.meta, ...(turnout ? {turnout: true} : {})},
      method: "post", path: `/tasks/${item.meta.task_id}/${protectedTaskAction(item.kind).path}`});
  }

  cacheKey(item) {
    return JSON.stringify([item.kind, item.id, item.enqueuedAt, item.meta.task_id, item.protectedBody]);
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
    const {key, binding} = await this.key(item.meta.task_id, envelope.draft_id);
    let value;
    try { value = await decryptDraft(key, commandAAD(binding, item), envelope); }
    catch { throw unavailable({unreadable: true}); }
    if (this.closed || value.body?.client_completion_id !== item.id) throw unavailable();
    this.remember(item, value.body, value.turnout);
    return true;
  }
}
