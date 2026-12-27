const DB_NAME = "equinesync_protected_recovery_v1";
const STORE = "ciphertext";

export const recoveryId = () => globalThis.crypto.randomUUID();
const encode = (bytes) => btoa(Array.from(bytes, (b) => String.fromCharCode(b)).join(""));
const decode = (value) => Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
export const recoveryAAD = (binding, revision) => {
  const value = { ...binding, revision };
  return new TextEncoder().encode(JSON.stringify(value, Object.keys(value).sort()));
};
export const importDraftKey = async (value) => {
  const raw = decode(value);
  try { return await globalThis.crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]); }
  finally { raw.fill(0); }
};
export const encryptDraft = async (key, binding, revision, value) => {
  const nonce = globalThis.crypto.getRandomValues(new Uint8Array(12));
  const plaintext = new TextEncoder().encode(JSON.stringify(value));
  try {
    const encrypted = await globalThis.crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData: recoveryAAD(binding, revision) }, key, plaintext);
    return { nonce_b64: encode(nonce), ciphertext_b64: encode(new Uint8Array(encrypted)) };
  } finally { plaintext.fill(0); }
};
export const decryptDraft = async (key, binding, snapshot) => {
  const plaintext = new Uint8Array(await globalThis.crypto.subtle.decrypt({ name: "AES-GCM", iv: decode(snapshot.nonce_b64), additionalData: recoveryAAD(binding, snapshot.revision) }, key, decode(snapshot.ciphertext_b64)));
  try { return JSON.parse(new TextDecoder().decode(plaintext)); }
  finally { plaintext.fill(0); }
};

const isBlank = (value) => value === null || value === undefined || value === "" || value === false
  || (Array.isArray(value) ? value.every(isBlank) : typeof value === "object" && Object.values(value).every(isBlank));

// A discard authorizes removal of its exact acknowledged snapshot only.
// An offline branch, conflict archive or completion receipt is not that copy.
export const matchesDiscardReceipt = (record, receipt) => Boolean(
  receipt?.discarded === true && receipt?.binding?.draft_id === receipt.draft_id &&
  record?.draft_id === receipt.draft_id && !record.conflict_archive && !record.completed &&
  receipt.write_id && record.write_id === receipt.write_id &&
  Number.isSafeInteger(receipt.snapshot_revision) && record.revision === receipt.snapshot_revision &&
  Number.isSafeInteger(receipt.discarded_revision) && receipt.discarded_revision >= receipt.snapshot_revision
);

// A prepared reply may use only its exact current encrypted input. Another
// unfinished raw writer remains a separate copy even when visible text matches.
export const isolatedParticipantRecord = (records, prepared) => {
  if (!prepared?.draft_id) return false;
  const raw = records.filter(record => record.draft_id === prepared.draft_id);
  const matches = raw.filter(record => record.id === prepared.id && record.write_id === prepared.write_id
    && record.revision === prepared.revision && sameCiphertext(record, prepared));
  if (matches.length !== 1 || matches[0].completed || matches[0].conflict_archive) return false;
  const completedIds = new Set(raw.filter(record => record.completed && !record.conflict_archive).map(record => record.record_id));
  return raw.every(record => record === matches[0] || record.completed || record.acknowledged
    || record.conflict_archive || completedIds.has(record.id));
};

// No payload, key, token or signed URL is stored outside the authenticated
// ciphertext. Resolve writes on transaction completion, never request success.
export const createDraftJournal = (indexedDB = globalThis.indexedDB) => {
  const open = () => new Promise((resolve, reject) => {
    if (!indexedDB) { reject(new Error("Private recovery storage is unavailable.")); return; }
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "id" });
    request.onerror = () => reject(new Error("Private recovery storage could not open."));
    request.onblocked = () => reject(new Error("Close another outdated tab to prepare private recovery."));
    request.onsuccess = () => resolve(request.result);
  });
  const transaction = async (mode, operation) => {
    const db = await open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, mode);
      let result;
      tx.oncomplete = () => { db.close(); resolve(result); };
      tx.onabort = tx.onerror = () => { db.close(); reject(new Error("Private recovery was not preserved on this device.")); };
      try { operation(tx.objectStore(STORE), (value) => { result = value; }, tx); }
      catch (error) { tx.abort(); }
    });
  };
  return {
    draftIds: () => transaction("readonly", (store, done) => {
      const req = store.getAll();
      req.onsuccess = () => done([...new Set(req.result.map((r) => r.draft_id || r.control_for_draft_id).filter((id) => typeof id === "string" && id))]);
    }),
    removeDiscarded: (receipt) => transaction("readwrite", (store, done) => {
      let removed = 0;
      const req = store.openCursor();
      req.onsuccess = () => { const cursor = req.result; if (cursor) {
        if (matchesDiscardReceipt(cursor.value, receipt)) { cursor.delete(); removed += 1; }
        cursor.continue();
      } else done(removed); };
    }),
    list: (draftId) => transaction("readonly", (store, done) => {
      const req = store.getAll();
      req.onsuccess = () => done(req.result.filter((r) => r.draft_id === draftId));
    }),
    put: (record) => transaction("readwrite", (store, done) => {
      store.put(record);
      const req = store.getAll();
      req.onsuccess = () => done(req.result.filter((r) => r.draft_id === record.draft_id && r.id !== record.id && !r.acknowledged && !r.completed && !r.conflict_archive));
    }),
    acknowledge: (record) => transaction("readwrite", (store, done) => {
      const req = store.get(record.id);
      req.onsuccess = () => {
        const matches = req.result?.write_id === record.write_id;
        if (matches) store.put({ ...record, acknowledged: true });
        done(matches);
      };
    }),
    adopt: (record, newId) => transaction("readwrite", (store, done, tx) => {
      const req = store.get(record.id);
      req.onsuccess = () => {
        if (req.result?.write_id !== record.write_id) { tx.abort(); return; }
        const copy = { ...record, id: newId };
        store.put(copy); store.delete(record.id); done(copy);
      };
    }),
    archive: (records, extraCopies = []) => transaction("readwrite", (store, done, tx) => {
      let remaining = records.length;
      const finish = () => {
        for (const record of records) store.put({ ...record, conflict_archive: true });
        for (const copy of extraCopies) store.put(copy);
        done(true);
      };
      if (!remaining) { finish(); return; }
      for (const record of records) {
        const req = store.get(record.id);
        req.onsuccess = () => {
          if (req.result?.write_id !== record.write_id) { tx.abort(); return; }
          remaining -= 1; if (!remaining) finish();
        };
      }
    }),
    // Participant dispatch controls are encrypted side records in the same
    // store, not raw input or domain completion receipts. Generic input
    // archive/discard paths cannot prune their history.
    participantControls: (draftId) => transaction("readonly", (store, done) => {
      const req = store.getAll();
      req.onsuccess = () => done(req.result.filter((r) => r.control_for_draft_id === draftId));
    }),
    createParticipantOrigin: (origin, head) => transaction("readwrite", (store, done) => {
      const req = store.getAll();
      req.onsuccess = () => {
        if (req.result.some((r) => r.control_for_draft_id === origin.control_for_draft_id)) { done(false); return; }
        store.put(origin); store.put(head); done(true);
      };
    }),
    admitParticipantDispatch: (origin, head, dispatch, nextHead, prepared) => transaction("readwrite", (store, done) => {
      const req = store.getAll();
      req.onsuccess = () => {
        const records = req.result.filter((r) => r.control_for_draft_id === origin.control_for_draft_id);
        const same = (a,b) => a && b && a.id === b.id && a.write_id === b.write_id && a.revision === b.revision && sameCiphertext(a,b);
        if (!isolatedParticipantRecord(req.result,prepared) || records.length !== 2 || !same(records.find(r => r.id === origin.id),origin) || !same(records.find(r => r.id === head.id),head) || records.some(r => r.id === dispatch.id)) { done(false); return; }
        store.put(dispatch); store.put(nextHead); done(true);
      };
    }),
    remove: (id) => transaction("readwrite", (store) => store.delete(id)),
    finish: (draftId, record) => transaction("readwrite", (store) => store.put({ ...record, id: `${draftId}:completed:${record.write_id}`, draft_id: draftId, completed: true, record_id: record.id })),
    removeDraft: (draftId) => transaction("readwrite", (store) => {
      const req = store.openCursor();
      req.onsuccess = () => { const cursor = req.result; if (cursor) { if (cursor.value.draft_id === draftId) cursor.delete(); cursor.continue(); } };
    }),
  };
};

const sameCiphertext = (a, b) => a && b && a.nonce_b64 === b.nonce_b64 && a.ciphertext_b64 === b.ciphertext_b64;
// The account copy is this record's write: its exact ciphertext, or, where the server re-encrypted a copy it
// redacted (barn walk notes and voice transcripts), the write id and revision the server reports for it.
const serverHolds = (record, data) => Boolean(sameCiphertext(record, data?.snapshot)
  || (record?.write_id && data?.snapshot && data.snapshot_write_id === record.write_id && data.snapshot.revision === record.revision));
const errorCode = (error) => error?.response?.data?.detail?.code;
export const recoveryError = (error) => {
  if (error?.response?.status === 401 || error?.response?.status === 403) return "Recovery is locked until your current access is confirmed.";
  if (error?.response?.status === 409) return errorCode(error) === "recovery_source_changed" ? "The source changed. This private draft needs review before it can be restored." : "Another draft revision exists. Both copies are retained; resolve the conflict before continuing.";
  return "Private recovery is unavailable. Keep this page open; your latest input may not be preserved.";
};

// Local encryption/commit never waits for network mirroring. Each live writer
// gets its own branch; competing unsynced branches are preserved, never merged.
export class ProtectedDraftSession {
  constructor({ api, journal = createDraftJournal(), onState = () => {} }) {
    this.api = api; this.journal = journal; this.onState = onState;
    this.writer = recoveryId();
    try { this.deviceId = localStorage.getItem("equinesync_recovery_device_v1") || recoveryId(); localStorage.setItem("equinesync_recovery_device_v1", this.deviceId); }
    catch { this.deviceId = this.writer; }
    this.localChain = Promise.resolve();
    this.key = null; this.locked = false; this.conflicted = false;
    this.latest = null; this.record = null; this.sequence = 0; this.mirroring = false;
    this.unacknowledgedMirror = null;
  }
  async reportBranch(record, state, draftId = this.id) {
    if (this.locked || !record?.write_id || !Number.isSafeInteger(record.revision)) return;
    // Metadata only. Failure cannot erase input or claim every device is known.
    try { await this.api.post(`/recovery-drafts/${draftId}/branches`, {
      device_id: this.deviceId, branch_id: record.id || this.writer,
      revision: record.revision, write_id: record.write_id, state,
    }, this.requestConfig({ timeout: 5000 })); } catch { /* next reconnect retries current inventory */ }
  }
  state(status, error = null) { this.onState({ status, error }); }
  validateContext(data, descriptor, expectedUser, expectedBarn) {
    const expected = { user_id: expectedUser, barn_id: expectedBarn, adapter: descriptor.adapter, subject_id: descriptor.subject_id || null, record_id: descriptor.record_id || null, source_version: descriptor.source_version || null };
    if (!data?.binding || data.binding.draft_id !== data.draft_id || data.binding.schema_version !== 1
        || (descriptor.draft_id && descriptor.draft_id !== data.draft_id)
        || Object.entries(expected).some(([key, value]) => data.binding[key] !== value)) throw new Error("Recovery context was not confirmed.");
  }
  requestConfig(extra = {}) { return { ...extra, _expectedUser: this.expectedUser, _expectedBarn: this.expectedBarn }; }
  async open(descriptor, expectedUser, expectedBarn, { reviewCompletion = false } = {}) {
    this.descriptor = descriptor; this.expectedUser = expectedUser; this.expectedBarn = expectedBarn;
    this.state("preparing");
    const { data } = await this.api.post("/recovery-drafts/open", descriptor, this.requestConfig());
    if (this.locked) return null;
    this.validateContext(data, descriptor, expectedUser, expectedBarn);
    this.descriptor = descriptor; this.expectedUser = expectedUser; this.expectedBarn = expectedBarn;
    this.binding = data.binding; this.id = data.draft_id; this.revision = data.revision;
    this.key = await importDraftKey(data.key_b64);
    // The response key is not retained in the session, journal or hook state.
    delete data.key_b64;
    // Cleanup failure cannot masquerade as account acknowledgment or erase
    // unknown work. It also must not prevent opening an otherwise valid draft.
    await this.reconcileDisposed().catch(() => {});
    const records = await this.journal.list(this.id);
    for (const record of records) this.reportBranch(record, record.acknowledged && serverHolds(record, data) ? "acknowledged" : "retained");
    this.retainedCopies = records.some((record) => record.conflict_archive);
    if (this.locked) { this.key = null; return null; }
    // A response can be lost after the mirror committed. Its exact ciphertext
    // is an acknowledgment, including on a later mount with a new writer id.
    // Without updating the local receipt it looks like a competing tab.
    for (const record of records) {
      if (!record.acknowledged && serverHolds(record, data)) await this.journal.acknowledge(record);
    }
    const completions = records.filter((record) => record.completed && !record.conflict_archive);
    const completedIds = new Set(completions.map((record) => record.record_id));
    const pending = [];
    for (const record of records.filter((r) => !r.completed && !r.acknowledged && !r.conflict_archive && !completedIds.has(r.id) && !serverHolds(r, data))) {
      const value = await decryptDraft(this.key, this.binding, record);
      if (value?._recovery_completed !== true) pending.push(record);
    }
    const serverValue = data.snapshot ? await decryptDraft(this.key, this.binding, data.snapshot) : null;
    const serverCompleted = serverValue?._recovery_completed === true;
    if (serverCompleted || completions.length) {
      const knownSnapshot = !data.snapshot || serverCompleted || completions.some((record) => serverHolds(record, data))
        || records.some((record) => completedIds.has(record.id) && serverHolds(record, data));
      if (pending.length || !knownSnapshot) {
        this.conflicted = true;
        this.state("conflict", "A submitted action is recorded, and separate unfinished input is retained. Review the unfinished copies before continuing.");
        return { conflict: true };
      }
      // Never delete a shared draft/key on one writer's acknowledgment. A
      // late/offline competing writer may still need that key for its copy.
      if (!serverCompleted) {
        // Retire only known-completed/control copies before this new writer
        // mirrors its marker; keep the receipt active until that mirror acks.
        await this.journal.archive(records.filter((record) => !record.completed && !pending.includes(record)), []);
        await this.write({ _recovery_completed: true }); await this.synchronize();
      }
      await this.journal.archive(records.filter((record) => record.completed || completedIds.has(record.id)), []);
      // A sent reply's own pre-send copy is archived above, so on a later open it is no longer in `completedIds`. It is that
      // reply, not separate work: counting it would hold the next reply on this device for ever.
      const sentCopies = new Set(records.filter((record) => record.completed).map((record) => record.record_id));
      this.latest = null; this.record = null; this.retainedCopies = records.some((record) => record.conflict_archive && !record.completed && !sentCopies.has(record.id));
      this.state("ready");
      return { restored: false, retainedCopies: this.retainedCopies, ...(reviewCompletion ? { completionReviewed: true } : {}) };
    }
    if (pending.length > 1 || pending.some((r) => r.expected_revision !== this.revision)) {
      this.conflicted = true; this.state("conflict", "Separate private revisions are retained. Resolve the conflict before restoring.");
      return { conflict: true };
    }
    if (pending.length === 1) {
      const old = pending[0];
      const value = await decryptDraft(this.key, this.binding, old);
      // Copy before removing the old writer; if it resumes, its next write
      // remains a separate branch and conflict detection stops mirroring.
      this.record = await this.journal.adopt(old, `${this.id}:${this.writer}`);
      this.latest = value; this.state("device");
      return { value, restored: true, retainedCopies: this.retainedCopies };
    }
    if (data.snapshot) {
      const value = await decryptDraft(this.key, this.binding, data.snapshot);
      this.latest = value; this.state("account");
      return { value, restored: true, retainedCopies: this.retainedCopies };
    }
    this.state("ready"); return { restored: false, retainedCopies: this.retainedCopies };
  }
  write(value) {
    if (!this.key || this.locked || this.sealing || this.conflicted) return Promise.reject(new Error("Recovery is not ready to preserve this edit."));
    // Snapshot now, so caller mutation cannot change an already queued revision.
    const snapshot = JSON.parse(JSON.stringify(value));
    this.latest = snapshot;
    const sequence = ++this.sequence;
    this.state("preserving");
    const operation = this.localChain.catch(() => {}).then(async () => {
      if (this.locked || !this.key) throw new Error("Recovery is locked.");
      const expected = this.revision;
      const encrypted = await encryptDraft(this.key, this.binding, expected + 1, snapshot);
      const record = { id: `${this.id}:${this.writer}`, draft_id: this.id, expected_revision: expected, revision: expected + 1, write_id: recoveryId(), sequence, ...encrypted, acknowledged: false };
      const others = await this.journal.put(record);
      this.reportBranch(record, "retained");
      this.record = record;
      if (others.length) { this.conflicted = true; this.state("conflict", "Another tab has unfinished changes. Both private copies are retained."); return; }
      if (sequence === this.sequence) this.state("device");
      this.mirror();
    });
    this.localChain = operation;
    operation.catch(() => this.state("error", "Your latest input was not preserved. Keep this page open and retry recovery."));
    return operation;
  }
  mirror() {
    if (this.mirrorTask) return this.mirrorTask;
    const sent = this.record;
    const task = this.sendMirror();
    this.mirrorTask = task;
    task.finally(() => {
      if (this.mirrorTask === task) this.mirrorTask = null;
      if (!this.locked && !this.conflicted && !this.unacknowledgedMirror && this.record && this.record !== sent && !this.record.acknowledged) this.mirror();
    });
    return task;
  }
  async sendMirror() {
    if (this.mirroring || this.locked || this.conflicted || (!this.unacknowledgedMirror && (!this.record || this.record.acknowledged))) return;
    this.mirroring = true;
    // A timeout does not prove the last encrypted write was uncommitted.
    // Reconcile that exact write identity before publishing a newer local edit.
    const sent = this.unacknowledgedMirror || this.record;
    try {
      // Encryption/IndexedDB commit may overlap the prior network receipt.
      // Rebase only against a revision already acknowledged to this session;
      // a genuine external 409 still stops below without fetching/overwriting.
      if (sent.expected_revision < this.revision) {
        await this.write(this.latest);
        return;
      }
      if (sent.expected_revision > this.revision) {
        this.conflicted = true;
        this.state("conflict", "This private revision needs review before it can be synchronized.");
        return;
      }
      this.unacknowledgedMirror = sent;
      const { data } = await this.api.put(`/recovery-drafts/${this.id}`, {
        expected_revision: sent.expected_revision, write_id: sent.write_id,
        nonce_b64: sent.nonce_b64, ciphertext_b64: sent.ciphertext_b64,
      }, this.requestConfig({ timeout: 10000 }));
      if (this.locked) return;
      this.unacknowledgedMirror = null;
      this.revision = data.revision;
      if (this.record?.write_id === sent.write_id) {
        const acknowledged = { ...sent, acknowledged: true };
        await this.journal.acknowledge(acknowledged);
        this.reportBranch(acknowledged, "acknowledged");
        // A newer local write may have completed during this transaction.
        if (this.record?.write_id === sent.write_id) { this.record = acknowledged; if (!this.conflicted && sent.sequence === this.sequence) this.state("account"); }
      } else {
        // A local edit committed while this network write was pending. Rebase
        // only this writer's latest raw value after the known server receipt.
        await this.write(this.latest);
      }
    } catch (error) {
      if (this.locked) return;
      if (error?.response?.status === 409) { this.conflicted = true; this.state("conflict", recoveryError(error)); }
      else if ([401, 403].includes(error?.response?.status)) { await this.seal(); this.state("locked", recoveryError(error)); }
      else {
        // A validation refusal is a known non-commit. Transport/server errors
        // remain uncertain, so a later edit/reconnect retries the same private
        // write only; it never retries a domain command or forces a revision.
        // So is a 404 recovery_denied: the server refused what the copy names before storing it (FD-27, a draft may
        // not newly name a record its person lost), so the next value goes as a new write, not this one again.
        const refusedName = error?.response?.status === 404 && error?.response?.data?.detail?.code === "recovery_denied";
        if ([413, 422].includes(error?.response?.status) || refusedName) this.unacknowledgedMirror = null;
        this.state("device", "Preserved on this device. Account synchronization needs attention.");
      }
    } finally {
      this.mirroring = false;
      // Do not spin on a failed network request. A new edit, reconnect or explicit flush
      // can retry the same write identity; no domain action is ever retried.
    }
  }
  async reconcileDisposed() {
    if (!this.journal.draftIds || !this.journal.removeDiscarded || this.locked) return;
    const ids = await this.journal.draftIds();
    for (let offset = 0; offset < ids.length; offset += 100) {
      if (this.locked || this.sealing) return;
      const { data } = await this.api.post("/recovery-drafts/dispositions", { draft_ids: ids.slice(offset, offset + 100) }, this.requestConfig());
      if (this.locked || this.sealing) return;
      for (const receipt of data?.receipts || []) {
        if (!ids.includes(receipt.draft_id) || receipt.binding?.user_id !== this.expectedUser || receipt.binding?.barn_id !== this.expectedBarn) continue;
        await this.journal.removeDiscarded(receipt);
      }
    }
  }
  async retryMirror() {
    // The online event may arrive before an offline request rejects. Wait
    // for that attempt, then retry the same encrypted private write only.
    await this.localChain;
    if (this.mirrorTask) await this.mirrorTask;
    if (!this.key || this.locked || this.sealing || this.conflicted || this.completed) return false;
    await this.reconcileDisposed().catch(() => {});
    await this.mirror();
    return true;
  }
  async synchronize() {
    await this.localChain;
    for (let attempt = 0; this.record && !this.record.acknowledged && attempt < 10; attempt += 1) {
      const before = this.record.write_id;
      const task = this.mirror();
      await task;
      await this.localChain;
      const nextMirrorPending = this.mirrorTask && this.mirrorTask !== task;
      if (this.conflicted || this.locked || (before === this.record?.write_id && !this.record?.acknowledged && !nextMirrorPending)) throw new Error("Private account synchronization needs attention.");
    }
    if (this.record && !this.record.acknowledged) throw new Error("Private account synchronization needs attention.");
  }
  async flush() {
    await this.localChain;
    if (!this.key || this.locked || this.conflicted) throw new Error("Private recovery is not ready.");
    this.mirror();
    return true;
  }
  async readConflicts(currentValue) {
    if (this.locked) throw new Error("Sign in again before reviewing private copies.");
    const { data } = await this.api.get(`/recovery-drafts/${this.id}`, this.requestConfig());
    this.validateContext(data, this.descriptor, this.expectedUser, this.expectedBarn);
    const key = await importDraftKey(data.key_b64); delete data.key_b64;
    if (this.locked) return [];
    this.key = key;
    const records = await this.journal.list(this.id);
    const completedReceipts = records.filter((record) => record.completed);
    const completedIds = new Set(completedReceipts.map((record) => record.record_id));
    const completedSnapshot = completedReceipts.some((record) => serverHolds(record, data));
    const choices = [];
    const serverValue = data.snapshot ? await decryptDraft(key, this.binding, data.snapshot) : null;
    const serverCompleted = serverValue?._recovery_completed === true;
    if (data.snapshot && !completedSnapshot && !serverCompleted) choices.push({ id: "account", label: "Copy saved to your account", value: serverValue });
    for (const record of records) {
      if (record.completed || completedIds.has(record.id) || serverHolds(record, data) || completedReceipts.some((receipt) => sameCiphertext(receipt, record))) continue;
      const value = await decryptDraft(key, this.binding, record);
      if (value?._recovery_completed === true) continue;
      choices.push({ id: record.id, label: record.conflict_archive ? "Previously retained copy on this device" : "Saved private copy on this device", value });
    }
    // An empty box is nothing to keep, and choosing it would write over the record that the reply was sent.
    if (currentValue && !(serverCompleted && isBlank(currentValue)) && !choices.some((choice) => JSON.stringify(choice.value) === JSON.stringify(currentValue))) choices.push({ id: "current", label: "Current input on this screen", value: JSON.parse(JSON.stringify(currentValue)) });
    this.conflictChoices = { choices, records, revision: data.revision, snapshot: data.snapshot };
    return choices;
  }
  async resolveConflict(choiceId) {
    const known = this.conflictChoices;
    const choice = known?.choices.find((entry) => entry.id === choiceId);
    if (!choice || this.locked) throw new Error("Review the current private copies first.");
    const { data } = await this.api.get(`/recovery-drafts/${this.id}`, this.requestConfig());
    this.validateContext(data, this.descriptor, this.expectedUser, this.expectedBarn);
    delete data.key_b64;
    if (data.revision !== known.revision) throw new Error("The account copy changed. Review the retained copies again.");
    const extras = [];
    if (data.snapshot && known.choices.some((entry) => entry.id === "account")) extras.push({
      id: `${this.id}:retained:${recoveryId()}`, draft_id: this.id, write_id: recoveryId(), expected_revision: data.revision - 1,
      ...data.snapshot, conflict_archive: true, acknowledged: true,
    });
    // Edits entered while authorization was loading are an equally important
    // branch. Encrypt that in-memory copy before selecting a different one.
    const current = known.choices.find((entry) => entry.id === "current");
    if (current) extras.push({ id: `${this.id}:retained:${recoveryId()}`, draft_id: this.id, write_id: recoveryId(),
      expected_revision: data.revision, revision: data.revision + 1,
      ...await encryptDraft(this.key, this.binding, data.revision + 1, current.value), conflict_archive: true, acknowledged: true });
    await this.journal.archive(known.records, extras);
    this.retainedCopies = true;
    this.revision = data.revision; this.writer = recoveryId(); this.record = null;
    // Only explicit selection after fresh authorization may retire this hold.
    this.unacknowledgedMirror = null;
    this.conflicted = false; this.conflictChoices = null;
    await this.write(choice.value);
    return choice.value;
  }
  async discard() {
    await this.localChain;
    if (this.conflicted) throw new Error("Review the retained private copies before deleting a draft.");
    if (this.mirroring) throw new Error("Wait for private synchronization before deleting this draft.");
    const { data } = await this.api.delete(`/recovery-drafts/${this.id}`, this.requestConfig({ params: { expected_revision: this.revision } }));
    if (this.locked || this.sealing) return false;
    this.validateContext(data, this.descriptor, this.expectedUser, this.expectedBarn);
    if (data.draft_id !== this.id || data.discarded !== true || data.discarded_revision !== this.revision) throw new Error("Draft disposition was not confirmed. Retain the device copies.");
    if (this.journal.removeDiscarded) await this.journal.removeDiscarded(data);
    await this.reportBranch({ id: this.record?.id || this.writer, revision: data.snapshot_revision, write_id: data.write_id }, "discarded");
    await this.seal(); this.state("completed"); return true;
  }
  async complete() {
    // A receipt names only this writer's encrypted revision, never all work
    // sharing the draft. Keep the key available for competing offline copies.
    await this.localChain.catch(() => {});
    if (!this.id) return false;
    if (!this.record && this.latest && !this.conflicted && !this.locked) await this.write(this.latest);
    if (this.record) await this.journal.finish(this.id, this.record);
    try {
      if (this.conflicted || this.locked) throw new Error("Separate private input requires review.");
      await this.write({ _recovery_completed: true });
      await this.synchronize();
    } catch { /* writer-specific known receipt is retained; never resubmit */ }
    await this.seal(); this.state("completed"); return true;
  }
  async seal() {
    this.sealing = true;
    let ok = true;
    try { await this.localChain; } catch { ok = false; }
    this.locked = true; this.key = null; this.latest = null; this.conflictChoices = null;
    return ok;
  }
}
