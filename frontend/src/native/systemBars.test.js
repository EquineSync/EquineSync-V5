// The shell's two system bar states (9 Nov 2026): light icons through the boot
// screen (capacitor.config.json), then one switch to the default when the boot
// class leaves <html>. The plugin mock is a Proxy like Capacitor's, so a loader
// that resolved with the plugin itself would hang and fail by timeout.
const config = require("../../capacitor.config.json");

const mockSetStyle = jest.fn(async () => undefined);
let mockNative = true;

jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative }));
jest.mock("@capacitor/core", () => ({
  SystemBarsStyle: { Dark: "DARK", Light: "LIGHT", Default: "DEFAULT" },
  SystemBars: new Proxy({}, {
    get(_target, prop) {
      if (prop === "setStyle") return mockSetStyle;
      return () => new Promise((_resolve, reject) => reject(new Error(`"${String(prop)}()" is not implemented`)));
    },
  }),
}));

const { BOOT_CLASS, followBootScreenForSystemBars } = require("./systemBars");

const html = document.documentElement;
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
// What Capacitor's SystemBars injects: the real inset when the page draws under the bars, 0 when it pads.
const insetTop = (value) => html.style.setProperty("--safe-area-inset-top", value);

beforeEach(() => insetTop("24px"));
afterEach(() => {
  mockNative = true;
  mockSetStyle.mockReset();
  mockSetStyle.mockImplementation(async () => undefined);
  html.classList.remove(BOOT_CLASS);
  html.style.removeProperty("--safe-area-inset-top");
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

test("in the shell the style switches once, to the default, when the boot screen clears", async () => {
  html.classList.add(BOOT_CLASS);
  const switched = followBootScreenForSystemBars();
  await flush();
  expect(mockSetStyle).not.toHaveBeenCalled();
  html.classList.add("unrelated");                     // another class change is not the boot clearing
  await flush();
  expect(mockSetStyle).not.toHaveBeenCalled();
  html.classList.remove(BOOT_CLASS);
  await expect(switched).resolves.toBe(true);
  html.classList.remove("unrelated");
  html.classList.add(BOOT_CLASS);                       // the observer is gone: no second call
  html.classList.remove(BOOT_CLASS);
  await flush();
  expect(mockSetStyle).toHaveBeenCalledTimes(1);
  expect(mockSetStyle).toHaveBeenCalledWith({ style: "DEFAULT" });
});

test("if the boot screen has already cleared, it switches at once", async () => {
  await expect(followBootScreenForSystemBars()).resolves.toBe(true);
  expect(mockSetStyle).toHaveBeenCalledWith({ style: "DEFAULT" });
});

test("a failed call leaves the bars as they are and does not throw", async () => {
  mockSetStyle.mockImplementation(async () => { throw new Error("no window"); });
  const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
  await expect(followBootScreenForSystemBars()).resolves.toBe(false);
  expect(mockSetStyle).toHaveBeenCalledTimes(1);
  warn.mockRestore();
});

test.each([["0px"], [""], ["not a length"]])(
  "padded (inset %p) keeps the light icons: no call is made", async (inset) => {
    insetTop(inset);
    html.classList.add(BOOT_CLASS);
    const switched = followBootScreenForSystemBars();
    html.classList.remove(BOOT_CLASS);
    await expect(switched).resolves.toBe(false);
    expect(mockSetStyle).not.toHaveBeenCalled();
  });

test("the inset is read once, when the boot screen clears", async () => {
  insetTop("0px");                                     // padded while the boot screen shows
  html.classList.add(BOOT_CLASS);
  const switched = followBootScreenForSystemBars();
  insetTop("24px");                                    // the page draws under the bars by the time it clears
  html.classList.remove(BOOT_CLASS);
  await expect(switched).resolves.toBe(true);
  insetTop("0px");                                     // later changes are not followed
  html.classList.add(BOOT_CLASS);
  html.classList.remove(BOOT_CLASS);
  await flush();
  expect(mockSetStyle).toHaveBeenCalledTimes(1);
});

test("if the inset cannot be read, the light icons stay", async () => {
  jest.spyOn(window, "getComputedStyle").mockImplementation(() => { throw new Error("no style"); });
  await expect(followBootScreenForSystemBars()).resolves.toBe(false);
  expect(mockSetStyle).not.toHaveBeenCalled();
});
