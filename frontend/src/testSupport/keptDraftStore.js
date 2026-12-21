// A stand-in for the encrypted private-draft store (lib/protectedDraftJournal), for tests that run a screen on its real
// editor hooks. kept is what the next visit reopens; writes is every save in order, with the state of the action it held.
// As in the real store the newest value wins and saving takes time (encryption, then the device's database).
import { act } from "@testing-library/react";

export const kept = new Map(), writes = [];
export const emptyStore = () => { kept.clear(); writes.length = 0; };
export const settle = () => act(async () => { await new Promise((done) => setTimeout(done, 60)); });
const pause = () => new Promise((done) => setTimeout(done, 5));

export const journal = {
  recoveryError: () => "Recovery unavailable",
  ProtectedDraftSession: class {
    constructor(options) { this.options = options; }
    async open(context) {
      this.id = `${context.adapter}:${context.subject_id}`; this.key = {};
      this.options.onState({ status: "ready" });
      const value = kept.get(this.id);
      return value ? { restored: true, value: JSON.parse(value) } : { restored: false };
    }
    async write(value) {
      this.latest = value; kept.set(this.id, JSON.stringify(value));
      writes.push([this.id, value.pendingCreate?.state || null]); await pause();
    }
    async flush() { await pause(); return true; }
    async synchronize() { this.record = { acknowledged: true }; return true; }
    async complete() { kept.delete(this.id); this.options.onState({ status: "completed" }); return true; }
    async discard() { kept.delete(this.id); return true; }
    async seal() { this.locked = true; this.key = null; return true; }
    async mirror() {} async retryMirror() {} state(status) { this.options.onState({ status }); }
  },
};
