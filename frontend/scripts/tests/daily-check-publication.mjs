// Run with Node 24's test runner. Two workers run the submitted queue code and
// share a disposable directory representing the origin's localStorage.
import assert from "node:assert/strict";
import {mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {registerHooks} from "node:module";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {isMainThread, locks, parentPort, Worker, workerData} from "node:worker_threads";
import {once} from "node:events";
import test from "node:test";

const user = {id: "synthetic-person", barn_id: "synthetic-barn"};
const id = "shared-check";
const prefix = `equine_write_queue_v1:${user.id}:${user.barn_id}:records:`;
const commandKey = prefix + id;
const pathFor = (dir, key) => join(dir, encodeURIComponent(key));
const read = (dir, key) => {
  try { return readFileSync(pathFor(dir, key), "utf8"); }
  catch (error) { if (error.code === "ENOENT") return null; throw error; }
};
const write = (dir, key, value) => writeFileSync(pathFor(dir, key), value);

async function runTab() {
  const {dir, tab, gate} = workerData;
  const latch = new Int32Array(gate);
  // Load the actual ES modules as the app bundler would. No network adapter.
  registerHooks({
    resolve(specifier, context, next) {
      if (specifier === "./api") return {url: "data:text/javascript,export const api={post(){throw Error('unexpected send')}}", shortCircuit: true};
      return next(specifier.startsWith("./") && !specifier.endsWith(".js") ? specifier + ".js" : specifier, context);
    },
  });
  const queue = await import("../../src/lib/writeQueue.js");
  const {TaskCompletionProtection} = await import("../../src/lib/taskCompletionProtection.js");
  const {importDraftKey} = await import("../../src/lib/protectedDraftJournal.js");
  const key = await importDraftKey(Buffer.alloc(32, 7).toString("base64"));
  TaskCompletionProtection.prototype.openKey = async function(subject) {
    return {key, binding: {draft_id: "fixture", subject_id: subject, user_id: this.userId, barn_id: this.barnId}};
  };
  Object.defineProperty(navigator, "locks", {value: {request(name, callback) {
    const pending = locks.request(name, callback);
    if (tab === "B") parentPort.postMessage("requested");
    return pending;
  }}});
  let paused = false;
  queue.__setStorageForTests(() => {
    let enumerating = false;
    const keys = () => readdirSync(dir).map(decodeURIComponent);
    return {
      get length() { return keys().length; },
      key(index) { enumerating = true; return keys()[index] ?? null; },
      getItem(key) {
        const value = read(dir, key);
        if (tab === "A" && !paused && key === commandKey && !enumerating && value && !JSON.parse(value).item.protectedBody) {
          paused = true;
          parentPort.postMessage("read original");
          if (Atomics.wait(latch, 0, 0, 10000) === "timed-out") throw Error("peer did not reach publication");
        }
        return value;
      },
      setItem(key, value) {
        write(dir, key, value);
        if (key === commandKey) parentPort.postMessage({published: JSON.parse(value).item});
      },
      removeItem(key) { rmSync(pathFor(dir, key), {force: true}); },
    };
  });
  queue.setWriteQueueContext(user);
  await queue.processQueue();
  queue.setWriteQueueContext(null);
  queue.setWriteQueueContext(user);
  const row = queue.load()[0];
  parentPort.postMessage({status: row.errorStatus, state: row.state});
}

if (!isMainThread) {
  // A pending Node LockManager request alone does not keep a worker alive.
  // Keep its event loop available until the tab finishes or the existing test deadline expires.
  let deadline;
  try {
    await Promise.race([runTab(), new Promise((_, reject) => {
      deadline = setTimeout(() => reject(new Error("tab did not finish publication")), 20000);
    })]);
  } finally {
    clearTimeout(deadline);
  }
} else {
  test("overlapping seal attempts preserve the first envelope and the intervening genuine refusal", {timeout: 20000}, async () => {
    const dir = mkdtempSync(join(tmpdir(), "daily-check-publication-"));
    const gate = new SharedArrayBuffer(4);
    const latch = new Int32Array(gate);
    const wake = () => { Atomics.store(latch, 0, 1); Atomics.notify(latch, 0); };
    const workers = [];
    const writes = [];
    const status = [];
    function start(tab) {
      const worker = new Worker(new URL(import.meta.url), {workerData: {dir, tab, gate}});
      workers.push(worker);
      worker.on("message", message => {
        if (message.published) writes.push(message.published);
        if (message.state) status.push(message);
        // B either competes for the held origin lock or completes its write
        // while A holds the old readable value. Both schedules resume A once.
        if (tab === "B" && (message === "requested" || message.state)) wake();
      });
      return worker;
    }
    try {
      write(dir, commandKey, JSON.stringify({type: "command", id, order: 1, item: {
        id, kind: "daily_check", method: "post", path: "/horse-ledger/horse-a/daily-checks",
        body: {client_write_id: id, status: "ok"}, meta: {horse_id: "horse-a"}, state: "queued",
        enqueuedAt: new Date().toISOString(), attempts: 0,
      }}));
      const a = start("A");
      const aExit = once(a, "exit");
      const [phase] = await once(a, "message");
      assert.equal(phase, "read original");
      write(dir, prefix + "refusal", JSON.stringify({type: "event", id, eventId: "refusal", order: 2,
        change: {state: "failed", errorStatus: 422}}));
      const b = start("B");
      const exits = await Promise.all([aExit, once(b, "exit")]);
      assert.deepEqual(exits, [[0], [0]]);
      const final = JSON.parse(read(dir, commandKey)).item;
      assert.equal(final.sealedAfter, 2, "a late writer must preserve the genuine refusal");
      assert.equal(writes.length, 1, "exactly one tab publishes the envelope");
      assert.deepEqual(final.protectedBody, writes[0].protectedBody);
      assert.deepEqual(status, Array(2).fill({status: 422, state: "failed"}));
    } finally {
      wake();
      await Promise.all(workers.map(worker => worker.terminate()));
      rmSync(dir, {recursive: true, force: true});
    }
  });
}
