/**
 * The inline boot script in public/index.html (launch screen B, 8 Nov 2026).
 *
 * In the Capacitor shells it keeps the page Midnight Graphite with #root
 * hidden until React replaces the static fallback, so the launch screen does
 * not cut to a white page of fallback text. On the web it must do nothing.
 */
const fs = require("fs");
const path = require("path");

const html = fs.readFileSync(path.join(__dirname, "../../public/index.html"), "utf8");
const script = html.match(/<script id="es-native-boot">([\s\S]*?)<\/script>/)[1];

const BOOT = "es-native-boot";
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// index.html's own #root and fallback, so a change to the fallback's markup
// (the script keys on its <main>) fails here instead of in the shell.
const fallbackRoot = html.match(/<div id="root">[\s\S]*?<\/main>\s*<\/div>/)[0];

function parseFallback() {
  // What the HTML parser inserts after the head script has run.
  document.body.innerHTML = fallbackRoot;
}

function reactMounts() {
  // createRoot().render clears the container on its first commit.
  const root = document.getElementById("root");
  root.replaceChildren();
  const app = document.createElement("div");
  app.textContent = "app";
  root.appendChild(app);
}

afterEach(() => {
  delete window.androidBridge;
  delete window.webkit;
  document.documentElement.classList.remove(BOOT);
  document.body.innerHTML = "";
  jest.useRealTimers();
});

test("the boot script and its styles are in the head, before the body", () => {
  const head = html.slice(0, html.indexOf("<body>"));
  expect(head).toContain('<script id="es-native-boot">');
  expect(head).toMatch(/html\.es-native-boot,\s*html\.es-native-boot body\s*\{\s*background: #232734 !important;/);
  expect(head).toMatch(/html\.es-native-boot #root\s*\{\s*visibility: hidden;/);
});

test("on the web (no Capacitor bridge) the script changes nothing", async () => {
  const before = document.documentElement.outerHTML;
  new Function(script)();
  parseFallback();
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(false);
  expect(document.documentElement.getAttribute("style")).toBeNull();
  expect(document.querySelector("#root main").textContent).toContain("Every Horse. Every Task. In Sync.");
  document.body.innerHTML = "";
  expect(document.documentElement.outerHTML).toBe(before);
});

test("an object named webkit without the bridge handler is still the web", async () => {
  window.webkit = { messageHandlers: {} };
  new Function(script)();
  parseFallback();
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(false);
});

test.each([
  ["Android", () => { window.androidBridge = {}; }],
  ["iOS", () => { window.webkit = { messageHandlers: { bridge: {} } }; }],
])("in the %s shell the page stays dark until React replaces the fallback", async (_platform, installBridge) => {
  installBridge();
  new Function(script)();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  parseFallback();
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  reactMounts();
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(false);
});

test("if React never mounts, the page is shown again after 10 seconds", async () => {
  jest.useFakeTimers();
  window.androidBridge = {};
  new Function(script)();
  parseFallback();
  jest.advanceTimersByTime(9999);
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);
  jest.advanceTimersByTime(1);
  expect(document.documentElement.classList.contains(BOOT)).toBe(false);
});
