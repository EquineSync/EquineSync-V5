import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { ProtectedDraftSession, importDraftKey, encryptDraft, decryptDraft, recoveryAAD, matchesDiscardReceipt } from "./protectedDraftJournal";

Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.TextEncoder = TextEncoder; globalThis.TextDecoder = TextDecoder;
const clone = (value) => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const descriptor = { adapter: "ai_intake", subject_id: null, record_id: null, source_version: null };
const binding = { adapter: "ai_intake", barn_id: "barn-a", draft_id: "draft-a", record_id: null, schema_version: 1, source_version: null, subject_id: null, user_id: "user-a" };
const rawKey = Buffer.alloc(32, 7).toString("base64");

function fixture(accountBinding = binding) {
  const records = new Map();
  const journal = {
    list: jest.fn(async (id) => [...records.values()].filter((r) => r.draft_id === id).map(clone)),
    put: jest.fn(async (record) => { records.set(record.id, clone(record)); return [...records.values()].filter((r) => r.draft_id === record.draft_id && r.id !== record.id && !r.acknowledged && !r.completed && !r.conflict_archive); }),
    acknowledge: jest.fn(async (record) => { if (records.get(record.id)?.write_id !== record.write_id) return false; records.set(record.id, { ...clone(record), acknowledged: true }); return true; }),
    adopt: jest.fn(async (record, id) => { if (records.get(record.id)?.write_id !== record.write_id) throw new Error("Concurrent branch"); const next = { ...clone(record), id }; records.set(id, next); records.delete(record.id); return next; }),
    archive: jest.fn(async (values, extraCopies = []) => {
      if (values.some((r) => records.get(r.id)?.write_id !== r.write_id)) throw new Error("Concurrent branch");
      for (const r of values) records.set(r.id, { ...clone(r), conflict_archive: true });
      for (const copy of extraCopies) records.set(copy.id, clone(copy));
    }),
    remove: jest.fn(async (id) => records.delete(id)),
    finish: jest.fn(async (id, record) => records.set(`${id}:completed:${record.write_id}`, { ...clone(record), id: `${id}:completed:${record.write_id}`, draft_id: id, completed: true, record_id: record.id })),
    removeDraft: jest.fn(async (id) => { for (const [key, r] of records) if (r.draft_id === id) records.delete(key); }),
  };
  const server = { revision: 0, snapshot: null, deleted: false, write_id: null };
  const response = () => ({ data: { draft_id: accountBinding.draft_id, binding: clone(accountBinding), key_b64: rawKey, revision: server.revision, snapshot: clone(server.snapshot) } });
  const api = {
    post: jest.fn(async () => response()), get: jest.fn(async () => response()),
    put: jest.fn(async (_url, body) => {
      if (body.expected_revision !== server.revision) throw { response: { status: 409, data: { detail: { code: "recovery_conflict" } } } };
      server.revision += 1; server.write_id = body.write_id;
      server.snapshot = { revision: server.revision, nonce_b64: body.nonce_b64, ciphertext_b64: body.ciphertext_b64 };
      return { data: { revision: server.revision } };
    }),
    delete: jest.fn(async () => { server.deleted = true; return { data: { draft_id: binding.draft_id, binding: clone(binding), discarded: true, discarded_revision: server.revision, snapshot_revision: server.snapshot?.revision, write_id: server.write_id } }; }),
  };
  const states = [];
  const session = new ProtectedDraftSession({ api, journal, onState: (value) => states.push(value) });
  return { records, journal, server, api, states, session };
}
const open = (session) => session.open(descriptor, "user-a", "barn-a");

test.each(["retained after a recorded reply", "unfinished separate input"])("local %s has a neutral saved-copy label without changing custody", async (body) => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValue(new Error("offline"));
  const value = { form: { body, attachment_ids: [] }, pendingCreate: null };
  await f.session.write(value);
  const before = clone([...f.records.values()]);
  const choices = await f.session.readConflicts();
  expect(choices).toHaveLength(1);
  expect(choices[0].label).toBe("Saved private copy on this device");
  expect(choices[0].value).toEqual(value);
  expect([...f.records.values()]).toEqual(before);
  expect(f.api.delete).not.toHaveBeenCalled();
  expect(f.journal.archive).not.toHaveBeenCalled();
  await f.session.seal();
});

test("AES-GCM preserves raw values, binds scope/revision and imports a nonextractable key", async () => {
  const key = await importDraftKey(rawKey);
  expect(key.extractable).toBe(false);
  const value = { sourceText: "Private: 1.25 × 19.99", unknown: null, zero: 0, no: false, incomplete: "1." };
  const cipher = { revision: 1, ...await encryptDraft(key, binding, 1, value) };
  expect(await decryptDraft(key, binding, cipher)).toEqual(value);
  expect(JSON.stringify(cipher)).not.toContain("Private:");
  await expect(decryptDraft(key, { ...binding, barn_id: "wrong-barn" }, cipher)).rejects.toThrow();
  await expect(decryptDraft(key, binding, { ...cipher, revision: 2 })).rejects.toThrow();
  expect(new TextDecoder().decode(recoveryAAD(binding, 1))).toBe('{"adapter":"ai_intake","barn_id":"barn-a","draft_id":"draft-a","record_id":null,"revision":1,"schema_version":1,"source_version":null,"subject_id":null,"user_id":"user-a"}');
});

test.each(["user_id", "barn_id", "adapter", "subject_id", "record_id", "source_version", "schema_version", "draft_id"])("a wrong %s is rejected before key import or local lookup", async (field) => {
  const f = fixture();
  f.api.post.mockResolvedValue({ data: { draft_id: "draft-a", binding: { ...binding, [field]: "other" }, key_b64: "not-a-key", revision: 0 } });
  await expect(open(f.session)).rejects.toThrow("context");
  expect(f.journal.list).not.toHaveBeenCalled();
});

test("latest local edit commits while an earlier network mirror is still pending", async () => {
  const f = fixture(); await open(f.session);
  const network = deferred(); f.api.put.mockImplementation(() => network.promise);
  await f.session.write({ sourceText: "first" });
  await f.session.write({ sourceText: "last character" });
  const saved = [...f.records.values()][0];
  expect(await decryptDraft(f.session.key, binding, saved)).toEqual({ sourceText: "last character" });
  expect(f.api.put).toHaveBeenCalledTimes(1);
  expect(f.states.at(-1).status).toBe("device");
  await f.session.seal(); network.resolve({ data: { revision: 1 } });
});

test("device preservation status appears only after the journal commits", async () => {
  const f = fixture(); await open(f.session);
  const commit = deferred(); f.journal.put.mockImplementationOnce(() => commit.promise);
  f.api.put.mockRejectedValue(new Error("offline"));
  const saving = f.session.write({ sourceText: "still committing" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(f.states.at(-1).status).toBe("preserving");
  expect(f.api.put).not.toHaveBeenCalled();
  commit.resolve([]); await saving;
  expect(f.states.some((s) => s.status === "device")).toBe(true);
});

test("quota failure does not acknowledge storage or mirror unpreserved input", async () => {
  const f = fixture(); await open(f.session);
  f.journal.put.mockRejectedValue(new Error("quota"));
  await expect(f.session.write({ sourceText: "do not lose" })).rejects.toThrow("quota");
  expect(f.states.at(-1).status).toBe("error");
  expect(f.api.put).not.toHaveBeenCalled();
  expect(await f.session.seal()).toBe(false);
  expect(f.session.key).toBeNull();
});

test("reopen requires authenticated API access and restores ciphertext without any stored key", async () => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValue(new Error("offline"));
  await f.session.write({ sourceText: "secret hay notes", prompt: "untouched" });
  await f.session.seal();
  const stored = JSON.stringify([...f.records.values()]);
  expect(stored).not.toContain("secret hay notes"); expect(stored).not.toContain(rawKey); expect(stored).not.toContain("key_b64");
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(next)).value).toEqual({ sourceText: "secret hay notes", prompt: "untouched" });
  expect(f.api.post.mock.calls.filter(([path])=>path==="/recovery-drafts/open")).toHaveLength(2);
  expect(f.api.post.mock.calls.every(([path]) => path === "/recovery-drafts/open" || path.endsWith("/branches"))).toBe(true);
  await next.seal();
});

test("committed mirror with lost response is recognized by exact ciphertext on reopen", async () => {
  const f = fixture(); await open(f.session);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementation(async (...args) => { await realPut(...args); throw new Error("response lost"); });
  await f.session.write({ sourceText: "already mirrored" });
  await f.session.mirror(); await f.session.seal();
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(next)).value.sourceText).toBe("already mirrored");
  expect(f.api.put).toHaveBeenCalledTimes(1);
  f.api.put.mockImplementation(realPut);
  await next.write({ sourceText: "edited after single-tab reopen" }); await next.synchronize();
  expect(next.conflicted).toBe(false);
  await next.seal();
});

// A server that withholds a young rider's name re-encrypts the stored copy under a fresh nonce (barn walk notes and
// voice transcripts) and reports the write it came from, as core/input_recovery does.
async function redactingServer(f) {
  const key = await importDraftKey(rawKey);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementation(async (...args) => {
    const result = await realPut(...args);
    const value = await decryptDraft(key, binding, f.server.snapshot);
    const redacted = value?._recovery_completed ? value : { ...value, sourceText: String(value.sourceText).replace("Mia Lowe", "the rider") };
    if (!value?._recovery_completed) f.server.snapshot = { revision: f.server.revision, ...await encryptDraft(key, binding, f.server.revision, redacted) };
    return result;
  });
  const reply = async () => ({ data: { draft_id: binding.draft_id, binding: clone(binding), key_b64: rawKey, revision: f.server.revision,
    snapshot: clone(f.server.snapshot), snapshot_write_id: f.server.snapshot ? f.server.write_id : null } });
  f.api.post.mockImplementation(async (path) => (path === "/recovery-drafts/open" ? reply() : { data: {} }));
  f.api.get.mockImplementation(reply);
  return realPut;
}

test("a lost response for a copy the server redacted is recognized by its write id on reopen, not raised as a conflict", async () => {
  const f = fixture(); await redactingServer(f); await open(f.session);
  const redactingPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementation(async (...args) => { await redactingPut(...args); throw new Error("response lost"); });
  await f.session.write({ sourceText: "Mia Lowe left the gate open" });
  await f.session.mirror(); await f.session.seal();
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  const reopened = await open(next);
  expect(next.conflicted).toBe(false);
  expect(reopened.value.sourceText).toBe("the rider left the gate open");  // the account copy, as stored
  expect(f.api.put).toHaveBeenCalledTimes(1);
  f.api.put.mockImplementation(redactingPut);
  await next.write({ sourceText: "the rider left the gate open. Fly spray is low." }); await next.synchronize();
  expect(next.conflicted).toBe(false);
  await next.seal();
});

test("a failed completion mirror after a redacted save resumes fresh on reopen without a conflict", async () => {
  const f = fixture(); await redactingServer(f); await open(f.session);
  await f.session.write({ sourceText: "Mia Lowe left the gate open", pendingCreate: { state: "unknown" } }); await f.session.synchronize();
  const redactingPut = f.api.put.getMockImplementation();
  f.api.put.mockRejectedValue(new Error("offline"));
  await f.session.complete();
  f.api.put.mockImplementation(redactingPut);
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  const reopened = await open(next);
  expect(reopened.conflict).toBeUndefined();
  expect(reopened.restored).toBe(false);
});

test("two offline tabs keep distinct encrypted branches and explicit selection archives both", async () => {
  const f = fixture(); await open(f.session);
  const second = new ProtectedDraftSession({ api: f.api, journal: f.journal }); await open(second);
  const realPut = f.api.put.getMockImplementation(); f.api.put.mockRejectedValue(new Error("offline"));
  await f.session.write({ sourceText: "tab one" }); await second.write({ sourceText: "tab two" });
  expect(second.conflicted).toBe(true); expect(f.records.size).toBe(2);
  const choices = await second.readConflicts({ sourceText: "tab two" });
  expect(choices.map((x) => x.value.sourceText).sort()).toEqual(["tab one", "tab two"]);
  f.api.put.mockImplementation(realPut);
  const one = choices.find((x) => x.value.sourceText === "tab one");
  await second.resolveConflict(one.id); await second.synchronize();
  expect([...f.records.values()].filter((x) => x.conflict_archive)).toHaveLength(2);
  expect(await decryptDraft(second.key, binding, f.server.snapshot)).toEqual({ sourceText: "tab one" });
  expect(f.api.delete).not.toHaveBeenCalled();
  await f.session.seal(); await second.seal();
});

test("known domain completion writes an encrypted receipt marker without deleting shared keys", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "input", pendingCreate: { state: "unknown" } }); await f.session.synchronize();
  const key = f.session.key;
  expect(await f.session.complete()).toBe(true);
  expect(await decryptDraft(key, binding, f.server.snapshot)).toEqual({ _recovery_completed: true });
  expect(f.server.deleted).toBe(false); expect([...f.records.values()].some((record) => record.completed)).toBe(true);
  expect(f.api.post.mock.calls.filter(([path])=>!path.endsWith("/branches"))).toHaveLength(1);
});

test("failed completion mirror leaves a receipt and authorized reopen resumes fresh without re-submitting", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "input", pendingCreate: { state: "unknown" } }); await f.session.synchronize();
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockRejectedValue(new Error("offline"));
  await f.session.complete();
  f.api.put.mockImplementation(realPut);
  expect([...f.records.values()].some((r) => r.completed)).toBe(true);
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(next)).restored).toBe(false);
  expect(f.api.delete).not.toHaveBeenCalled();
  expect(f.api.post.mock.calls.every(([path]) => path === "/recovery-drafts/open" || path.endsWith("/branches"))).toBe(true);
});

test("sealing drops keys/plaintext and refuses later writes", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "private" }); await f.session.synchronize();
  await f.session.seal();
  expect(f.session.key).toBeNull(); expect(f.session.latest).toBeNull(); expect(f.session.conflictChoices).toBeNull();
  await expect(f.session.write({ sourceText: "late context" })).rejects.toThrow("not ready");
});

test("in-memory conflict input is encrypted and remains available after choosing the account copy", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "account value" }); await f.session.synchronize();
  f.session.conflicted = true;
  const choices = await f.session.readConflicts({ sourceText: "new input before key ready" });
  expect(choices.some((copy) => copy.id === "current")).toBe(true);
  await f.session.resolveConflict("account"); await f.session.synchronize();
  expect(JSON.stringify([...f.records.values()])).not.toContain("new input before key ready");
  const reopened = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(reopened)).retainedCopies).toBe(true);
  expect((await reopened.readConflicts()).some((copy) => copy.value.sourceText === "new input before key ready")).toBe(true);
  await f.session.seal(); await reopened.seal();
});

test("all recovery requests carry the originally authorized person and barn", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "scoped" }); await f.session.synchronize();
  await f.session.readConflicts(); await f.session.discard();
  const expected = { _expectedUser: "user-a", _expectedBarn: "barn-a" };
  expect(f.api.post.mock.calls[0][2]).toMatchObject(expected);
  expect(f.api.put.mock.calls[0][2]).toMatchObject(expected);
  expect(f.api.get.mock.calls[0][1]).toMatchObject(expected);
  expect(f.api.delete.mock.calls[0][1]).toMatchObject(expected);
});

test("another tab's unfinished input survives a concurrent domain completion and reload", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "submitted command", pendingCreate: { state: "unknown" } }); await f.session.synchronize();
  const other = new ProtectedDraftSession({ api: f.api, journal: f.journal }); await open(other);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockRejectedValue(new Error("offline"));
  await other.write({ sourceText: "other tab's unsent input", pendingCreate: null });
  await f.session.complete();
  expect(f.api.delete).not.toHaveBeenCalled();
  const reopened = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(reopened)).conflict).toBe(true);
  const choices = await reopened.readConflicts();
  expect(choices.some((copy) => copy.value.sourceText === "other tab's unsent input")).toBe(true);
  expect(choices.some((copy) => copy.value.sourceText === "submitted command")).toBe(false);
  expect(f.records.size).toBeGreaterThan(1);
  f.api.put.mockImplementation(realPut);
  const unfinished = choices.find((copy) => copy.value.sourceText === "other tab's unsent input");
  await reopened.resolveConflict(unfinished.id); await reopened.synchronize();
  const laterChoices = await reopened.readConflicts();
  expect(laterChoices.some((copy) => copy.value.sourceText === "submitted command")).toBe(false);
  expect(laterChoices.some((copy) => copy.value.sourceText === "other tab's unsent input")).toBe(true);
  await other.seal(); await reopened.seal();
});

test("a late offline edit after another tab completes remains decryptable and held", async () => {
  const f = fixture(); await open(f.session);
  await f.session.write({ sourceText: "submitted", pendingCreate: { state: "unknown" } }); await f.session.synchronize();
  const late = new ProtectedDraftSession({ api: f.api, journal: f.journal }); await open(late);
  await f.session.complete();
  await late.write({ sourceText: "late separate input", pendingCreate: null }); await late.mirror();
  expect(late.conflicted).toBe(true);
  const reopened = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect((await open(reopened)).conflict).toBe(true);
  expect((await reopened.readConflicts()).some((copy) => copy.value.sourceText === "late separate input")).toBe(true);
  expect(f.api.delete).not.toHaveBeenCalled(); await late.seal(); await reopened.seal();
});

test("own mirror acknowledgment during a later local commit rebases without a false conflict", async () => {
  const f = fixture(); await open(f.session);
  const network = deferred(), enteredCommit = deferred(), releaseCommit = deferred();
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementationOnce(() => network.promise);
  await f.session.write({ sourceText: "first" });
  const firstRequest = f.api.put.mock.calls[0];
  const realCommit = f.journal.put.getMockImplementation();
  f.journal.put.mockImplementationOnce(async (record) => {
    enteredCommit.resolve(record); await releaseCommit.promise; return realCommit(record);
  });
  const writing = f.session.write({ sourceText: "last character" });
  const pendingRecord = await enteredCommit.promise;
  expect(pendingRecord.expected_revision).toBe(0);
  network.resolve(await realPut(...firstRequest));
  await f.session.mirror();
  expect(f.session.revision).toBe(1);
  expect(f.states.at(-1).status).toBe("preserving");
  releaseCommit.resolve(); await writing; await f.session.synchronize();
  expect(f.session.conflicted).toBe(false);
  expect(f.api.put.mock.calls.map(([, body]) => body.expected_revision)).toEqual([0, 1]);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "last character" });
  expect(f.states.at(-1).status).toBe("account");
  await f.session.seal();
});

test("reconnect after an offline failure mirrors ciphertext without a domain command", async () => {
  const f = fixture(); await open(f.session);
  const realPut = f.api.put.getMockImplementation(); f.api.put.mockRejectedValue(new Error("offline"));
  await f.session.write({ sourceText: "offline final character" }); await f.session.mirror();
  expect(f.states.at(-1).status).toBe("device");
  f.api.put.mockImplementation(realPut); await f.session.retryMirror();
  expect(f.states.at(-1).status).toBe("account");
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "offline final character" });
  expect(f.api.post.mock.calls.map(([url]) => url).filter(url=>!url.endsWith("/branches"))).toEqual(["/recovery-drafts/open"]);
  await f.session.seal();
});
test("online retry is not lost when the preceding offline mirror is still in flight", async () => {
  const f = fixture(); await open(f.session);
  const network = deferred(); f.api.put.mockImplementationOnce(() => network.promise);
  await f.session.write({ sourceText: "offline input" });
  const retrying = f.session.retryMirror();
  network.reject(new Error("offline request finally rejected"));
  await retrying;
  expect(f.api.put).toHaveBeenCalledTimes(2);
  expect(f.api.put.mock.calls[1][1]).toEqual(f.api.put.mock.calls[0][1]);
  expect(f.states.at(-1).status).toBe("account");
  await f.session.seal();
});
test("reconnect never resolves a genuine conflict or reuses a sealed session key", async () => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValue({ response: { status: 409 } });
  await f.session.write({ sourceText: "conflicting input" }); await f.session.mirror();
  const calls = f.api.put.mock.calls.length;
  expect(await f.session.retryMirror()).toBe(false); expect(f.api.put).toHaveBeenCalledTimes(calls);
  await f.session.seal(); expect(await f.session.retryMirror()).toBe(false);
  expect(f.api.put).toHaveBeenCalledTimes(calls);
});

function dispositionFixture(f) {
  f.journal.draftIds = jest.fn(async () => [...new Set([...f.records.values()].map(r => r.draft_id))]);
  f.journal.removeDiscarded = jest.fn(async receipt => {
    let count = 0;
    for (const [id, record] of f.records) if (matchesDiscardReceipt(record, receipt)) { f.records.delete(id); count += 1; }
    return count;
  });
}
const receiptFor = (record, extra = {}) => ({ draft_id: record.draft_id, binding: { ...binding, draft_id: record.draft_id }, discarded: true,
  discarded_revision: record.revision, snapshot_revision: record.revision, write_id: record.write_id, ...extra });

test('discard removes only its acknowledged snapshot while offline and archived branches survive', async () => {
  const f = fixture(); await open(f.session); dispositionFixture(f);
  await f.session.write({ sourceText: 'reviewed discard' }); await f.session.synchronize();
  const record = [...f.records.values()][0];
  f.records.set('offline', { ...record, id: 'offline', write_id: 'newer', revision: record.revision + 1 });
  f.records.set('archive', { ...record, id: 'archive', conflict_archive: true });
  f.records.set('receipt', { ...record, id: 'receipt', completed: true });
  await f.session.discard();
  expect([...f.records.keys()].sort()).toEqual(['archive', 'offline', 'receipt']);
  expect(f.journal.removeDraft).not.toHaveBeenCalled();
});

test.each([
  ['wrong draft', { draft_id: 'foreign' }], ['wrong write', { write_id: 'foreign' }],
  ['wrong revision', { snapshot_revision: 99 }], ['no disposition', { discarded: false }],
  ['missing binding', { binding: null }], ['earlier disposition', { discarded_revision: -1 }]
])('a %s cannot authorize journal cleanup', (_name, extra) => {
  const record = { draft_id: 'draft-a', write_id: 'write-a', revision: 1 };
  expect(matchesDiscardReceipt(record, receiptFor(record, extra))).toBe(false);
});

test('reconnect removes only a known same-author receipt and never sends a domain command', async () => {
  const f = fixture(); await open(f.session); dispositionFixture(f);
  const record = { id: 'old', draft_id: 'old-draft', write_id: 'ack', revision: 4 }; f.records.set('old', record);
  f.records.set('unknown', { ...record, id: 'unknown', draft_id: 'unknown-draft', write_id: 'unsent' });
  f.api.post.mockResolvedValue({ data: { receipts: [receiptFor(record), receiptFor(f.records.get('unknown'), { binding: { ...binding, draft_id: 'unknown-draft', user_id: 'different' } })] } });
  await f.session.reconcileDisposed();
  expect([...f.records.keys()]).toEqual(['unknown']);
  expect(f.api.post.mock.calls.at(-1)).toEqual(['/recovery-drafts/dispositions', { draft_ids: ['old-draft', 'unknown-draft'] }, { _expectedUser: 'user-a', _expectedBarn: 'barn-a' }]);
  expect(f.api.delete).not.toHaveBeenCalled();
});

test('a delayed disposition response after lock cannot remove private device copies', async () => {
  const f = fixture(); await open(f.session); dispositionFixture(f);
  const record = { id: 'old', draft_id: 'old-draft', write_id: 'ack', revision: 4 }; f.records.set('old', record);
  const pending = deferred(); f.api.post.mockImplementation(() => pending.promise);
  const check = f.session.reconcileDisposed(); await new Promise(r => setTimeout(r, 0)); await f.session.seal();
  pending.resolve({ data: { receipts: [receiptFor(record)] } }); await check;
  expect(f.records.has('old')).toBe(true); expect(f.journal.removeDiscarded).not.toHaveBeenCalled();
});

test('missing discard acknowledgment retains all copies', async () => {
  const f = fixture(); await open(f.session); dispositionFixture(f);
  await f.session.write({ sourceText: 'keep' }); await f.session.synchronize();
  f.api.delete.mockResolvedValue({ data: { discarded: true } });
  await expect(f.session.discard()).rejects.toThrow('context');
  expect(f.records.size).toBe(1); expect(f.journal.removeDiscarded).not.toHaveBeenCalled();
});

test("committed mirror with lost acknowledgment keeps its exact write identity before newer local edits", async () => {
  const f = fixture(); await open(f.session);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementation(async (url, body) => {
    if (body.write_id === f.server.write_id) return { data: { revision: f.server.revision, replayed: true } };
    return realPut(url, body);
  });
  f.api.put.mockImplementationOnce(async (...args) => { await realPut(...args); throw new Error("Response lost after commit"); });
  await f.session.write({ sourceText: "first", pendingConfirmation: { request_id: "original-domain-id" } });
  await f.session.mirror();
  const original = clone(f.api.put.mock.calls[0][1]);
  await f.session.write({ sourceText: "latest", pendingConfirmation: null });
  await f.session.synchronize();
  expect(f.session.conflicted).toBe(false);
  expect(f.api.put.mock.calls[1][1]).toEqual(original);
  expect(f.api.put.mock.calls.map(([, body]) => body.expected_revision)).toEqual([0, 0, 1]);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "latest", pendingConfirmation: null });
  await f.session.seal();
});

test("edits during a lost acknowledgment stay local without an automatic replacement mirror", async () => {
  const f = fixture(); await open(f.session);
  const failure = deferred();
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementation(async (url, body) => body.write_id === f.server.write_id ?
    { data: { revision: f.server.revision, replayed: true } } : realPut(url, body));
  f.api.put.mockImplementationOnce(async (...args) => { await realPut(...args); await failure.promise; throw new Error("Unknown response"); });
  await f.session.write({ sourceText: "committed" });
  await f.session.write({ sourceText: "newer while pending" });
  await actTick(() => failure.resolve());
  expect(f.api.put).toHaveBeenCalledTimes(1);
  expect(f.session.conflicted).toBe(false);
  await f.session.retryMirror(); await f.session.synchronize();
  expect(f.api.put.mock.calls[1][1]).toEqual(f.api.put.mock.calls[0][1]);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "newer while pending" });
  await f.session.seal();
});

const actTick = async (fn) => { fn(); await new Promise((resolve) => setTimeout(resolve, 10)); };

test("an external writer after our unknown commit remains a real conflict until explicit copy selection", async () => {
  const f = fixture(); await open(f.session);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementationOnce(async (...args) => { await realPut(...args); throw new Error("Lost acknowledgment"); });
  await f.session.write({ sourceText: "our old input" }); await f.session.mirror();
  const first = clone(f.api.put.mock.calls[0][1]);
  const external = { sourceText: "another writer" };
  f.server.revision += 1; f.server.write_id = "external";
  f.server.snapshot = { revision: f.server.revision, ...await encryptDraft(f.session.key, binding, f.server.revision, external) };
  await f.session.write({ sourceText: "our latest input" }); await f.session.mirror();
  expect(f.api.put.mock.calls[1][1]).toEqual(first);
  expect(f.session.conflicted).toBe(true);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual(external);
  const choices = await f.session.readConflicts({ sourceText: "our latest input" });
  const ours = choices.find((choice) => choice.value.sourceText === "our latest input");
  expect(ours).toBeDefined();
  await f.session.resolveConflict(ours.id); await f.session.synchronize();
  expect(f.session.conflicted).toBe(false);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "our latest input" });
  expect([...f.records.values()].some((row) => row.conflict_archive)).toBe(true);
  await f.session.seal();
});

test("revoked authority on exact private retry locks newer input without another request", async () => {
  const f = fixture(); await open(f.session);
  const realPut = f.api.put.getMockImplementation();
  f.api.put.mockImplementationOnce(async (...args) => { await realPut(...args); throw new Error("Lost acknowledgment"); });
  await f.session.write({ sourceText: "first" }); await f.session.mirror();
  f.api.put.mockRejectedValueOnce({ response: { status: 403 } });
  await f.session.write({ sourceText: "newer retained" }); await f.session.mirror();
  expect(f.api.put.mock.calls[1][1]).toEqual(f.api.put.mock.calls[0][1]);
  expect(f.session.locked).toBe(true); expect(f.session.key).toBeNull();
  await expect(f.session.write({ sourceText: "forbidden" })).rejects.toThrow();
  expect(await f.session.retryMirror()).toBe(false);
  expect(f.api.put).toHaveBeenCalledTimes(2);
});

test("an uncommitted transport failure retries the exact private write before the latest value", async () => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValueOnce(new Error("No transport acknowledgment"));
  await f.session.write({ sourceText: "first" }); await f.session.mirror();
  await f.session.write({ sourceText: "latest" }); await f.session.synchronize();
  expect(f.api.put.mock.calls[1][1]).toEqual(f.api.put.mock.calls[0][1]);
  expect(f.api.put.mock.calls.map(([, body]) => body.expected_revision)).toEqual([0, 0, 1]);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "latest" });
  await f.session.seal();
});

test("known schema rejection permits a corrected private value without replaying invalid ciphertext", async () => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValueOnce({ response: { status: 422 } });
  await f.session.write({ sourceText: "invalid private shape" }); await f.session.mirror();
  const refused = f.api.put.mock.calls[0][1].write_id;
  await f.session.write({ sourceText: "corrected private shape" }); await f.session.synchronize();
  expect(f.api.put.mock.calls[1][1].write_id).not.toBe(refused);
  expect(f.session.conflicted).toBe(false);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "corrected private shape" });
  await f.session.seal();
});

test("a save the server refused for what it names (404 recovery_denied) is not sent again with the next value", async () => {
  // FD-27 (the lead on #1700, 17 Dec): a draft may not newly name a record the person lost. The refusal comes before
  // anything is stored, so it is a known non-commit, as a schema refusal is: the next value goes as a new write.
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValueOnce({ response: { status: 404, data: { detail: { code: "recovery_denied", message: "This service request is unavailable." } } } });
  await f.session.write({ sourceText: "names a fenced request" }); await f.session.mirror();
  const refused = f.api.put.mock.calls[0][1].write_id;
  await f.session.write({ sourceText: "names another request" }); await f.session.synchronize();
  expect(f.api.put.mock.calls[1][1].write_id).not.toBe(refused);
  expect(f.session.conflicted).toBe(false);
  expect(await decryptDraft(f.session.key, binding, f.server.snapshot)).toEqual({ sourceText: "names another request" });
  await f.session.seal();
});

test("any other 404 on a save stays uncertain, so the same private write is sent again", async () => {
  const f = fixture(); await open(f.session);
  f.api.put.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Not Found" } } });
  await f.session.write({ sourceText: "first" }); await f.session.mirror();
  await f.session.write({ sourceText: "second" }); await f.session.synchronize();
  expect(f.api.put.mock.calls[1][1].write_id).toBe(f.api.put.mock.calls[0][1].write_id);
  await f.session.seal();
});

test("completion review is opt-in and follows decrypt plus competing-branch checks", async () => {
 const f = fixture(); await open(f.session); await f.session.write({ sourceText: "completed input" }); await f.session.synchronize(); await f.session.complete();
 const explicit = new ProtectedDraftSession({ api: f.api, journal: f.journal }); const result = await explicit.open(descriptor, "user-a", "barn-a", { reviewCompletion: true });
 expect(result).toMatchObject({ restored: false, completionReviewed: true, retainedCopies: false });
 expect(f.api.delete).not.toHaveBeenCalled(); expect(f.server.deleted).toBe(false); await explicit.seal();
 const defaults = new ProtectedDraftSession({ api: f.api, journal: f.journal }); const original = await open(defaults);
 expect(original).not.toHaveProperty("completionReviewed"); await defaults.seal();
});
test("a sent reply's own archived copy is not a retained one, and a separate archived copy still is", async () => {
 const f = fixture(); await open(f.session); await f.session.write({ sourceText: "sent" }); await f.session.synchronize(); await f.session.complete(); await f.session.seal();
 for (const _ of [1, 2, 3]) {
  const next = new ProtectedDraftSession({ api: f.api, journal: f.journal });
  expect(await open(next)).toMatchObject({ restored: false, retainedCopies: false });
  await next.seal();
 }
 expect([...f.records.values()].filter((record) => record.conflict_archive && !record.completed).length).toBeGreaterThan(0);
 f.records.set("draft-a:other-tab", { id: "draft-a:other-tab", draft_id: "draft-a", write_id: "other", revision: 1, conflict_archive: true, acknowledged: true });
 const later = new ProtectedDraftSession({ api: f.api, journal: f.journal });
 expect(await open(later)).toMatchObject({ restored: false, retainedCopies: true });
 await later.seal();
});
test("an empty box can't write over the record that a reply was sent, and words in it are still offered", async () => {
 const f = fixture(); await open(f.session); await f.session.write({ sourceText: "sent" }); await f.session.synchronize(); await f.session.complete(); await f.session.seal();
 const next = new ProtectedDraftSession({ api: f.api, journal: f.journal }); await open(next);
 expect(await next.readConflicts({ form: { body: "", attachment_ids: [] }, pendingCreate: null })).toEqual([]);
 const words = { form: { body: "Typed late", attachment_ids: [] }, pendingCreate: null };
 expect((await next.readConflicts(words)).map((choice) => choice.id)).toEqual(["current"]);
 await next.seal();
});
test("opt-in completion review cannot bypass a pending encrypted offline branch", async () => {
 const f = fixture(); await open(f.session); await f.session.write({ sourceText: "sent input" }); await f.session.synchronize();
 const other = new ProtectedDraftSession({ api: f.api, journal: f.journal }); await open(other); const realPut = f.api.put.getMockImplementation(); f.api.put.mockRejectedValue(new Error("offline"));
 await other.write({ sourceText: "offline unsent branch", pendingCreate: null }); await f.session.complete(); f.api.put.mockImplementation(realPut);
 const next = new ProtectedDraftSession({ api: f.api, journal: f.journal }); const result = await next.open(descriptor, "user-a", "barn-a", { reviewCompletion: true });
 expect(result).toEqual({ conflict: true }); expect(result).not.toHaveProperty("completionReviewed"); expect((await next.readConflicts()).some(c => c.value.sourceText === "offline unsent branch")).toBe(true);
 expect(f.api.delete).not.toHaveBeenCalled(); await next.seal(); await other.seal();
});

test("correcting a refused boarding owner edit restores the finished draft from the account", async () => {
  const adapter = "quick_add_document_request";
  const f = fixture({ ...binding, adapter });
  const openRequest = (session) => session.open({ ...descriptor, adapter }, "user-a", "barn-a");
  const template = { template_id: "fictional-boarding-template" };
  const partialOwner = "fictional-adult-own";
  const finished = { form: { ...template, subject_user_id: "fictional-adult-owner",
    boarding_effective_from: "2025-10-01", boarding_effective_through: "2026-12-31" }, submission: null };
  const realPut = f.api.put.getMockImplementation();
  const refused = [];
  f.api.put.mockImplementation(async (url, body) => {
    const payload = await decryptDraft(f.session.key, f.session.binding, {
      revision: body.expected_revision + 1, ...body,
    });
    // Model the registered adapter's definitive refusal for an unknown owner.
    // The companion API case checks no account revision was committed.
    if (payload.form.subject_user_id === partialOwner) {
      refused.push(body.write_id);
      throw { response: { status: 422, data: { detail: {
        code: "boarding_draft_input_invalid", message: "Check the boarding request input and try again.",
      } } } };
    }
    return realPut(url, body);
  });

  await openRequest(f.session);
  await f.session.write({ form: template, submission: null });
  await f.session.synchronize();
  await f.session.write({ form: { ...template, subject_user_id: partialOwner }, submission: null });
  await f.session.mirror();
  expect(refused).toHaveLength(1);
  expect(f.server.revision).toBe(1);
  await f.session.write(finished);
  const device = [...f.records.values()][0];
  expect(await decryptDraft(f.session.key, f.session.binding, device)).toEqual(finished);
  await f.session.synchronize();

  // Reopen with a separate device journal and the same authorized account.
  const reopened = new ProtectedDraftSession({ api: f.api, journal: fixture().journal });
  expect((await openRequest(reopened)).value).toEqual(finished);
  expect(f.server.revision).toBe(2);
  expect(f.api.delete).not.toHaveBeenCalled();
  await reopened.seal();
  await f.session.seal();
});

test("boarding draft corrections preserve typed input and restore the completed account draft", async () => {
  const adapter = "quick_add_document_request";
  const f = fixture({ ...binding, adapter });
  const openRequest = (session) => session.open({ ...descriptor, adapter }, "user-a", "barn-a");
  const optional = { facility_countersigner_user_id: "fictional-manager", subject_student_profile_id: "fictional-linked-profile" };
  const selection = { ...optional, template_id: "fictional-boarding-template", subject_user_id: "fictional-adult-owner" };
  const earlyPrefixes = [
    { subject_student_profile_id: "fictional-linked-profi" },
    { facility_countersigner_user_id: "fictional-manag" },
  ];
  const prefixes = [
    { subject_user_id: "fictional-adult-own" },
    { ...selection, facility_countersigner_user_id: "fictional-manag" },
    { ...selection, subject_student_profile_id: "fictional-linked-profi" },
  ];
  const finished = { form: { ...selection, boarding_effective_from: "2025-10-01",
    boarding_effective_through: "2026-12-31" }, submission: null };
  const realPut = f.api.put.getMockImplementation();
  const refused = [];
  f.api.put.mockImplementation(async (url, body) => {
    const { form } = await decryptDraft(f.session.key, f.session.binding, {
      revision: body.expected_revision + 1, ...body,
    });
    if ([...earlyPrefixes, ...prefixes].some((prefix) => Object.entries(prefix).every(([field, text]) => form[field] === text))) {
      refused.push(body.write_id);
      throw { response: { status: 422, data: { detail: {
        code: "boarding_draft_input_invalid", message: "Check the boarding request input and try again.",
      } } } };
    }
    return realPut(url, body);
  });

  await openRequest(f.session);
  const edit = async (form) => {
    const value = { form, submission: null };
    await f.session.write(value);
    await f.session.mirror();
    const [local] = f.records.values();
    expect(await decryptDraft(f.session.key, f.session.binding, local)).toEqual(value);
  };
  await edit(prefixes[0]);
  const empty = clone(f.server);
  expect(empty).toMatchObject({ revision: 0, snapshot: null, write_id: null });
  for (const prefix of earlyPrefixes) {
    await edit(prefix);
    expect(f.server).toEqual(empty);
  }
  await f.session.write({ form: optional, submission: null });
  await f.session.synchronize();
  expect(f.server.revision).toBe(1);
  await f.session.write({ form: selection, submission: null });
  await f.session.synchronize();
  const prior = clone(f.server);
  expect(prior.revision).toBe(2);
  for (const prefix of prefixes.slice(1)) {
    await edit(prefix);
    expect(f.server).toEqual(prior);
  }
  expect(refused).toHaveLength(5);
  expect(new Set(refused).size).toBe(5);
  await f.session.write(finished);
  await f.session.synchronize();
  const reopened = new ProtectedDraftSession({ api: f.api, journal: fixture().journal });
  expect((await openRequest(reopened)).value).toEqual(finished);
  expect(f.server.revision).toBe(3);
  expect(f.api.delete).not.toHaveBeenCalled();
  await reopened.seal();
  await f.session.seal();
});
