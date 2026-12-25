// FF-39-R009: a device clears what the app keeps on it only when the server says its owner reported it lost, and
// confirms only once everything is gone.
import { webcrypto } from "crypto";
import fs from "fs";
import path from "path";
import { answerLostDevice, clearThisDevice, forgetLostDeviceQuestion, PROOF_KEY, resumeDeviceClear, tokenHint } from "./deviceClear";

const answered = (data) => ({ data });
const noAnswer = () => Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });
const refused = (status) => Object.assign(new Error("refused"), { response: { status } });

// A browser's stores: jsdom's own local and session storage, and a fake for what jsdom lacks.
const fakeBrowser = ({ failing = [] } = {}) => {
  const deleted = [], cachesDeleted = [];
  const indexedDB = {
    databases: async () => [{ name: "equinesync_protected_recovery_v1" }, { name: "left-by-an-older-build" }],
    deleteDatabase: (name) => {
      const request = {};
      setTimeout(() => {
        if (failing.includes(name)) { request.onerror?.(); return; }
        deleted.push(name); request.onsuccess?.();
      }, 0);
      return request;
    },
  };
  const caches = { keys: async () => ["shell-v1"], delete: async (key) => { cachesDeleted.push(key); return true; } };
  return { localStorage: window.localStorage, sessionStorage: window.sessionStorage, indexedDB, caches, deleted, cachesDeleted };
};

const keep = () => {
  window.localStorage.setItem("equine_write_queue_v1", JSON.stringify([{ id: "q1", kind: "daily_check" }]));
  window.localStorage.setItem("equine_refresh_token", "refresh-lost");
  window.sessionStorage.setItem("equine_today_filter", "mine");
};

beforeEach(() => { window.localStorage.clear(); window.sessionStorage.clear(); });

test("a device that was not reported lost keeps everything and asks nothing again", async () => {
  keep();
  const post = jest.fn(async () => answered({ clear: false }));
  expect(await answerLostDevice("refresh-lost", { post, browser: fakeBrowser() })).toBe(false);
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith("/auth/device-clear", { refresh_token: "refresh-lost" });
  expect(window.localStorage.getItem("equine_write_queue_v1")).not.toBeNull();
  expect(window.sessionStorage.getItem("equine_today_filter")).toBe("mine");
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("a device reported lost clears every store, then confirms", async () => {
  keep();
  const browser = fakeBrowser();
  const calls = [];
  const post = jest.fn(async (path) => {
    calls.push({ path, kept: window.localStorage.length, deleted: [...browser.deleted] });
    return answered(path === "/auth/device-clear" ? { clear: true } : { ok: true });
  });
  expect(await answerLostDevice("refresh-lost", { post, browser })).toBe("cleared");
  expect(window.localStorage.length).toBe(0);
  expect(window.sessionStorage.length).toBe(0);
  expect(browser.deleted.sort()).toEqual(["equinesync_private_attachments_v1", "equinesync_protected_recovery_v1", "left-by-an-older-build"]);
  expect(browser.cachesDeleted).toEqual(["shell-v1"]);
  // The confirmation leaves only once everything is gone.
  expect(calls.map((c) => c.path)).toEqual(["/auth/device-clear", "/auth/device-clear/done"]);
  expect(calls[1]).toMatchObject({ kept: 0 });
  expect(calls[1].deleted).toHaveLength(3);
  expect(post).toHaveBeenLastCalledWith("/auth/device-clear/done", { refresh_token: "refresh-lost" });
});

test("a store that could not be cleared is not confirmed, and is tried again at the next start", async () => {
  keep();
  const post = jest.fn(async (path) => answered(path === "/auth/device-clear" ? { clear: true } : { ok: true }));
  expect(await answerLostDevice("refresh-lost", { post, browser: fakeBrowser({ failing: ["equinesync_protected_recovery_v1"] }) })).toBe("incomplete");
  expect(post.mock.calls.map(([path]) => path)).toEqual(["/auth/device-clear"]);
  expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");

  const browser = fakeBrowser();
  expect(await resumeDeviceClear({ post, browser })).toBe("cleared");
  expect(post.mock.calls.map(([path]) => path)).toEqual(["/auth/device-clear", "/auth/device-clear", "/auth/device-clear/done"]);
  expect(browser.deleted).toContain("equinesync_protected_recovery_v1");
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("with no answer the device keeps its proof and asks again at the next start", async () => {
  keep();
  const lost = jest.fn(async () => { throw noAnswer(); });
  expect(await answerLostDevice("refresh-lost", { post: lost, browser: fakeBrowser() })).toBe(false);
  expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");
  expect(window.localStorage.getItem("equine_write_queue_v1")).not.toBeNull();   // nothing cleared on no answer

  const post = jest.fn(async (path) => answered(path === "/auth/device-clear" ? { clear: true } : { ok: true }));
  expect(await resumeDeviceClear({ post, browser: fakeBrowser() })).toBe("cleared");
  expect(window.localStorage.length).toBe(0);
});

test("cleared but unconfirmed for want of an answer: the confirmation is sent at the next start", async () => {
  keep();
  const post = jest.fn(async (path) => { if (path === "/auth/device-clear") return answered({ clear: true }); throw noAnswer(); });
  expect(await answerLostDevice("refresh-lost", { post, browser: fakeBrowser() })).toBe("cleared");
  expect(window.localStorage.getItem("equine_write_queue_v1")).toBeNull();
  expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");
  const again = jest.fn(async (path) => answered(path === "/auth/device-clear" ? { clear: true } : { ok: true }));
  await resumeDeviceClear({ post: again, browser: fakeBrowser() });
  expect(again).toHaveBeenLastCalledWith("/auth/device-clear/done", { refresh_token: "refresh-lost" });
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("a server fault or a rate limit is asked again; any other refusal is an answer", async () => {
  for (const status of [429, 503]) {
    window.localStorage.clear();
    await answerLostDevice("refresh-lost", { post: async () => { throw refused(status); }, browser: fakeBrowser() });
    expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");
  }
  window.localStorage.setItem(PROOF_KEY, "refresh-lost");
  expect(await resumeDeviceClear({ post: async () => { throw refused(422); }, browser: fakeBrowser() })).toBe(false);
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
  expect(await resumeDeviceClear({ post: jest.fn(), browser: fakeBrowser() })).toBe(false);   // nothing kept, nothing asked
});

test("a sign-in ends a kept question, so a later yes can't clear the next person's work", async () => {
  window.localStorage.setItem(PROOF_KEY, "refresh-lost");
  forgetLostDeviceQuestion();
  const post = jest.fn();
  expect(await resumeDeviceClear({ post, browser: fakeBrowser() })).toBe(false);
  expect(post).not.toHaveBeenCalled();
});

test("a device signed out with the others keeps its question when told to ask again, so a later report reaches it", async () => {
  keep();
  const notYet = jest.fn(async () => answered({ clear: false, ask_again: true }));
  expect(await answerLostDevice("refresh-lost", { post: notYet, browser: fakeBrowser() })).toBe(false);
  expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");
  expect(window.localStorage.getItem("equine_write_queue_v1")).not.toBeNull();   // nothing cleared on a no

  // Reported lost later: the next start asks again and clears.
  const post = jest.fn(async (path) => answered(path === "/auth/device-clear" ? { clear: true } : { ok: true }));
  expect(await resumeDeviceClear({ post, browser: fakeBrowser() })).toBe("cleared");
  expect(window.localStorage.length).toBe(0);
});

test("an answer that comes back after a different sign-in never keeps the question for later", async () => {
  const held = () => "refresh-of-the-next-person";
  const outcomes = {
    "told to ask again": async () => answered({ clear: false, ask_again: true }),
    "no answer": async () => { throw noAnswer(); },
    "a server fault": async () => { throw refused(503); },
  };
  for (const [name, post] of Object.entries(outcomes)) {
    window.localStorage.clear();
    window.localStorage.setItem(PROOF_KEY, "refresh-lost");
    expect(await answerLostDevice("refresh-lost", { post, browser: fakeBrowser(), held })).toBe(false);
    expect([name, window.localStorage.getItem(PROOF_KEY)]).toEqual([name, null]);
  }
  // A clearing left incomplete, or a confirmation that got no answer, is not kept either.
  window.localStorage.clear();
  const incomplete = async (path) => answered(path === "/auth/device-clear" ? { clear: true } : { ok: true });
  expect(await answerLostDevice("refresh-lost", { post: incomplete, held,
    browser: fakeBrowser({ failing: ["equinesync_protected_recovery_v1"] }) })).toBe("incomplete");
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
  const unconfirmed = async (path) => { if (path === "/auth/device-clear") return answered({ clear: true }); throw noAnswer(); };
  expect(await answerLostDevice("refresh-lost", { post: unconfirmed, held, browser: fakeBrowser() })).toBe("cleared");
  expect(window.localStorage.getItem(PROOF_KEY)).toBeNull();
});

test("while this device still holds the session it asks about, the question is kept as before", async () => {
  const held = () => "refresh-lost";
  expect(await answerLostDevice("refresh-lost", { post: async () => { throw noAnswer(); }, browser: fakeBrowser(), held })).toBe(false);
  expect(window.localStorage.getItem(PROOF_KEY)).toBe("refresh-lost");
});

test("the lost-device clearing is the app's only whole local storage clear, which other tabs rely on", () => {
  const src = path.resolve(__dirname, "..");
  const found = [];
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(js|jsx)$/.test(entry.name) && !/\.test\.(js|jsx)$/.test(entry.name) && !full.includes("testSupport")
               && /localStorage\??\.clear\(/.test(fs.readFileSync(full, "utf8"))) found.push(path.relative(src, full));
    }
  };
  walk(src);
  expect(found).toEqual([]);   // lib/deviceClear.js clears it through `storage?.clear()`, its only caller
});

test("clearing a browser without IndexedDB or caches still clears its storage", async () => {
  keep();
  expect(await clearThisDevice({ localStorage: window.localStorage, sessionStorage: window.sessionStorage })).toBe(true);
  expect(window.localStorage.length + window.sessionStorage.length).toBe(0);
});

test("a device finds its own row by the start of its token's hash", async () => {
  const saved = globalThis.crypto;
  Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
  try {
    // sha256("abc")
    expect(await tokenHint("abc")).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    expect(await tokenHint("")).toBeNull();
  } finally { Object.defineProperty(globalThis, "crypto", { value: saved, configurable: true }); }
});
