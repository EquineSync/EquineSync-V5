import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { ProtectedDraftSession, decryptDraft, importDraftKey } from "./protectedDraftJournal";
import { keepInvoicePreparation, INVOICE_PREPARATION_VERSION } from "./aiInvoicePreparationRecovery";
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.TextEncoder = TextEncoder; globalThis.TextDecoder = TextDecoder;
const clone = (value) => JSON.parse(JSON.stringify(value));
const descriptor = { adapter: "ai_invoice_preparation", subject_id: null, record_id: "preparation", source_version: INVOICE_PREPARATION_VERSION };
const binding = { ...descriptor, barn_id: "barn-a", draft_id: "draft-a", schema_version: 1, user_id: "user-a" };
const rawKey = Buffer.alloc(32, 7).toString("base64");
const value = { preparationId: "preparation", scope: { owner_id: "payer" }, edits: { one: { quantity: "1.", review_note: "Unfinished private note" } }, pendingConfirmation: null };
function fixture(overrides = {}) {
  const binding = { ...descriptor, barn_id: "barn-a", draft_id: "draft-a", schema_version: 1, user_id: "user-a", ...overrides };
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
  const response = () => ({ data: { draft_id: binding.draft_id, binding: clone(binding), key_b64: rawKey, revision: server.revision, snapshot: clone(server.snapshot) } });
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

const keep = (f, extra = {}) => keepInvoicePreparation({ value, userId: "user-a", barnId: "barn-a", api: f.api, journal: f.journal, isCurrent: () => true, ...extra });
test("handoff uses bound encrypted private recovery and waits for exact account acknowledgment", async () => {
 const f = fixture(); await expect(keep(f)).resolves.toBe(true);
 expect(f.api.post).toHaveBeenCalledWith("/recovery-drafts/open", descriptor, expect.objectContaining({ _expectedUser: "user-a", _expectedBarn: "barn-a" }));
 expect(f.server.revision).toBe(1); expect([...f.records.values()].every(r => r.acknowledged)).toBe(true);
 expect(await decryptDraft(await importDraftKey(rawKey), binding, f.server.snapshot)).toEqual(value);
 expect(JSON.stringify([...f.records.values()])).not.toContain("Unfinished private note");
 expect(f.api.delete).not.toHaveBeenCalled(); expect(f.journal.finish).not.toHaveBeenCalled();
});
test("a conflicting retained destination is not overwritten or completed", async () => {
 const f = fixture(); await f.session.open(descriptor, "user-a", "barn-a");
 await f.session.write({ ...value, edits: { one: { quantity: "other private raw value" } } }); await f.session.synchronize(); await f.session.seal();
 const before = clone(f.server); await expect(keep(f)).rejects.toThrow("Separate private input");
 expect(f.server).toEqual(before); expect(f.api.delete).not.toHaveBeenCalled();
});
test("unacknowledged destination cannot qualify the handoff and encrypted local input stays retained", async () => {
 const f = fixture(); f.api.put.mockRejectedValue(new Error("lost response"));
 await expect(keep(f)).rejects.toThrow("synchronization"); expect(f.records.size).toBe(1);
 expect([...f.records.values()][0].acknowledged).not.toBe(true); expect(f.api.delete).not.toHaveBeenCalled();
});
test("identity change after open stops before any mirror write", async () => {
 const f = fixture(); let current = true; const original = f.api.post.getMockImplementation();
 f.api.post.mockImplementation(async (...args) => { const result = await original(...args); current = false; return result; });
 await expect(keep(f, { isCurrent: () => current })).rejects.toThrow("attention"); expect(f.api.put).not.toHaveBeenCalled();
});
test("pending confirmation is refused before private handoff calls", async () => {
 const f = fixture(); await expect(keep(f, { value: { ...value, pendingConfirmation: { action: "confirm", body: { request_id: "original" } } } })).rejects.toThrow("cannot be switched");
 expect(f.api.post).not.toHaveBeenCalled();
});

test("legacy migration retains encrypted original history while fresh input and resumed preparation have separate contexts", async () => {
 const destination = fixture(); const legacy = fixture({ record_id: "new", draft_id: "draft-new" });
 const api = {
   post: jest.fn((path, body, config) => (body.record_id === "new" ? legacy : destination).api.post(path, body, config)),
   put: jest.fn((path, ...args) => (path === "/recovery-drafts/draft-new" ? legacy : destination).api.put(path, ...args)),
   delete: jest.fn(),
 };
 const options = { api, journal: destination.journal };
 const original = new ProtectedDraftSession(options);
 const legacyDescriptor = { ...descriptor, record_id: "new" };
 await original.open(legacyDescriptor, "user-a", "barn-a"); await original.write(value); await original.synchronize();
 await keepInvoicePreparation({ ...options, value, userId: "user-a", barnId: "barn-a", isCurrent: () => true });
 await original.complete();
 const next = new ProtectedDraftSession(options); const fresh = await next.open(legacyDescriptor, "user-a", "barn-a");
 expect(fresh.restored).toBe(false);
 const resumed = new ProtectedDraftSession(options); const restored = await resumed.open(descriptor, "user-a", "barn-a");
 expect(restored).toEqual(expect.objectContaining({ restored: true, value }));
 expect([...destination.records.values()].some(r => r.draft_id === "draft-new" && r.conflict_archive)).toBe(true);
 expect(api.delete).not.toHaveBeenCalled();
 await next.seal(); await resumed.seal();
});
