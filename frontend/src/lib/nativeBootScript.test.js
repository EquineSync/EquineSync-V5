/**
 * The inline boot script in public/index.html (launch screen B, 8 Nov 2026).
 *
 * In the Capacitor shells it keeps the page Midnight Graphite with #root
 * hidden until the first screen has drawn (React has replaced the static
 * fallback and a direct child of the app wrapper is at least half the
 * viewport tall), so the launch
 * screen does not cut to a white page of fallback text, nor to a bare page
 * while "/" renders only its redirect (9 Nov 2026). On the web it must do
 * nothing.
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
  // What the HTML parser inserts after the head script has run. #root is height 100% (index.css), so it is
  // screen-tall before anything has drawn.
  document.body.innerHTML = fallbackRoot;
  document.getElementById("root").dataset.height = String(window.innerHeight);
}

// jsdom has no layout, so a screen's height is given by a data attribute.
const realOffsetHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight");
beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
    configurable: true,
    get() { return Number(this.dataset.height || 0); },
  });
});
afterAll(() => {
  Object.defineProperty(HTMLElement.prototype, "offsetHeight", realOffsetHeight);
});

function reactMounts() {
  // createRoot().render clears the container on its first commit: the .App wrapper with, at "/" in the
  // shell, only a redirect inside, which draws nothing.
  const root = document.getElementById("root");
  root.replaceChildren();
  const wrapper = document.createElement("div");
  wrapper.className = "App";
  wrapper.dataset.height = String(window.innerHeight);    // .App is min-height 100vh, so it is screen-tall too
  const toasts = document.createElement("section");       // sonner's toast list, 0px until a toast shows
  wrapper.appendChild(toasts);
  root.appendChild(wrapper);
  return wrapper;
}

function screenDraws(wrapper, height = window.innerHeight) {
  const screen = document.createElement("div");
  screen.dataset.height = String(height);
  screen.textContent = "Sign in";
  wrapper.appendChild(screen);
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
])("in the %s shell the page stays dark until the first screen has drawn", async (_platform, installBridge) => {
  installBridge();
  new Function(script)();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  parseFallback();
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  const wrapper = reactMounts();               // only the redirect: nothing drawn yet
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  screenDraws(wrapper, 100);                   // a toast or a small element is not a screen
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);

  screenDraws(wrapper);
  await flush();
  expect(document.documentElement.classList.contains(BOOT)).toBe(false);
});

test("once React has mounted, the page is shown after 1.5 seconds even if no screen-sized element appears", async () => {
  jest.useFakeTimers();
  window.androidBridge = {};
  new Function(script)();
  parseFallback();
  await Promise.resolve();
  reactMounts();
  await Promise.resolve();
  jest.advanceTimersByTime(1000);
  screenDraws(document.querySelector(".App"), 100);     // later small changes do not restart the 1.5 seconds
  await Promise.resolve();
  jest.advanceTimersByTime(499);
  expect(document.documentElement.classList.contains(BOOT)).toBe(true);
  jest.advanceTimersByTime(1);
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
