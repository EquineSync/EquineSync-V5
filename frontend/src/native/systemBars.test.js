// The shell's two system bar states (9 Nov 2026): light icons (DARK) through the boot screen, then one switch
// to dark icons (LIGHT) where the page draws under the bars. The plugin mock is a Proxy like Capacitor's, so a
// loader that resolved with the plugin itself would hang and fail by timeout.
const config = require("../../capacitor.config.json");

const mockSetStyle = jest.fn(async () => undefined);
let mockNative = true;
let mockPlatform = "android";

jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative, nativePlatform: () => mockPlatform }));
jest.mock("@capacitor/core", () => ({
  SystemBarsStyle: { Dark: "DARK", Light: "LIGHT", Default: "DEFAULT" },
  SystemBars: new Proxy({}, {
    get(_target, prop) {
      if (prop === "setStyle") return mockSetStyle;
      return () => new Promise((_resolve, reject) => reject(new Error(`"${String(prop)}()" is not implemented`)));
    },
  }),
}));

const { BOOT_CLASS, INSET_WATCH_MS, followBootScreenForSystemBars } = require("./systemBars");

const html = document.documentElement;
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const microtasks = async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); };
// What Capacitor's SystemBars injects: the real inset when the page draws under the bars, 0 when it pads.
const insetTop = (value) => html.style.setProperty("--safe-area-inset-top", value);
const styles = () => mockSetStyle.mock.calls.map(([arg]) => arg.style);

beforeEach(() => insetTop("24px"));
afterEach(() => {
  mockNative = true;
  mockPlatform = "android";
  mockSetStyle.mockReset();
  mockSetStyle.mockImplementation(async () => undefined);
  html.classList.remove(BOOT_CLASS);
  html.style.removeProperty("--safe-area-inset-top");
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("the shell starts with light bar icons from its config", () => {
  expect(config.plugins.SystemBars).toEqual({ style: "DARK" });
});

test("on the web nothing is called", async () => {
  mockNative = false;
  html.classList.add(BOOT_CLASS);
  await expect(followBootScreenForSystemBars()).resolves.toBe(false);
  html.classList.remove(BOOT_CLASS);
  await flush();
  expect(mockSetStyle).not.toHaveBeenCalled();
});

test("with the boot screen showing it resets to light icons, then switches once to dark icons when it clears", async () => {
  html.classList.add(BOOT_CLASS);
  const switched = followBootScreenForSystemBars();
  await flush();
  expect(styles()).toEqual(["DARK"]);                 // a reload or barn switch kept the plugin's last style
  html.classList.add("unrelated");                     // another class change is not the boot clearing
  await flush();
  expect(styles()).toEqual(["DARK"]);
  html.classList.remove(BOOT_CLASS);
  await expect(switched).resolves.toBe(true);
  html.classList.add(BOOT_CLASS);                       // the observer is gone: no further call
  html.classList.remove(BOOT_CLASS, "unrelated");
  await flush();
  expect(styles()).toEqual(["DARK", "LIGHT"]);         // LIGHT, not DEFAULT: there is no dark theme
});

test("if the boot screen has already cleared, it switches at once and does not reset", async () => {
  await expect(followBootScreenForSystemBars()).resolves.toBe(true);
  expect(styles()).toEqual(["LIGHT"]);
});

test("a failed call leaves the bars as they are, does not throw, and says why", async () => {
  mockSetStyle.mockImplementation(async () => { throw new Error("no window"); });
  const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
  await expect(followBootScreenForSystemBars()).resolves.toBe(false);
  expect(mockSetStyle).toHaveBeenCalledTimes(1);
  expect(warn).toHaveBeenCalledWith("[system bars] could not set the Light style", expect.any(Error));
});

test("iOS switches when the boot screen clears, with no injected inset", async () => {
  mockPlatform = "ios";
  html.style.removeProperty("--safe-area-inset-top");
  html.classList.add(BOOT_CLASS);
  const switched = followBootScreenForSystemBars();
  html.classList.remove(BOOT_CLASS);
  await expect(switched).resolves.toBe(true);
  expect(styles()).toEqual(["DARK", "LIGHT"]);
});

test("Android: 0 when the boot screen clears, then the real inset within 5 seconds, switches once", async () => {
  jest.useFakeTimers();
  insetTop("0px");
  html.classList.add(BOOT_CLASS);
  const switched = followBootScreenForSystemBars();
  html.classList.remove(BOOT_CLASS);
  await microtasks();
  jest.advanceTimersByTime(INSET_WATCH_MS - 100);
  insetTop("24px");                                    // Capacitor's round trip lands
  await microtasks();
  await expect(switched).resolves.toBe(true);
  insetTop("0px");
  insetTop("30px");                                    // later changes are not followed
  await microtasks();
  expect(styles()).toEqual(["DARK", "LIGHT"]);
});

test.each([["0px"], [""], ["not a length"]])(
  "Android padded (inset %p for the whole 5 seconds) keeps the light icons, and a later inset is not followed",
  async (inset) => {
    jest.useFakeTimers();
    insetTop(inset);
    html.classList.add(BOOT_CLASS);
    const switched = followBootScreenForSystemBars();
    html.classList.remove(BOOT_CLASS);
    await microtasks();
    insetTop("0px");                                   // Capacitor writes 0 again: still padded
    await microtasks();
    jest.advanceTimersByTime(INSET_WATCH_MS);
    await expect(switched).resolves.toBe(false);
    insetTop("24px");
    await microtasks();
    expect(styles()).toEqual(["DARK"]);
  });

test("if the inset cannot be read, the light icons stay", async () => {
  jest.useFakeTimers();
  jest.spyOn(window, "getComputedStyle").mockImplementation(() => { throw new Error("no style"); });
  const switched = followBootScreenForSystemBars();
  jest.advanceTimersByTime(INSET_WATCH_MS);
  await expect(switched).resolves.toBe(false);
  expect(mockSetStyle).not.toHaveBeenCalled();
});

test("leaving the page stops the watch", async () => {
  insetTop("0px");
  const switched = followBootScreenForSystemBars();
  window.dispatchEvent(new Event("pagehide"));
  await expect(switched).resolves.toBe(false);
  insetTop("24px");
  await flush();
  expect(mockSetStyle).not.toHaveBeenCalled();
});
