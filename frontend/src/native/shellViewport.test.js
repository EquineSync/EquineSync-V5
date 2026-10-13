import { pinShellViewport, SHELL_VIEWPORT } from "./shellViewport";

const WEB_VIEWPORT = "width=device-width, initial-scale=1, viewport-fit=cover";

const withMeta = () => {
  document.head.innerHTML = `<meta name="viewport" content="${WEB_VIEWPORT}" />`;
  return document.querySelector('meta[name="viewport"]');
};

afterEach(() => { delete window.Capacitor; });

test("inside the shell the viewport scale is pinned", () => {
  window.Capacitor = { isNativePlatform: () => true, getPlatform: () => "ios" };
  const meta = withMeta();
  expect(pinShellViewport()).toBe(true);
  expect(meta.getAttribute("content")).toBe(SHELL_VIEWPORT);
  expect(SHELL_VIEWPORT).toContain("maximum-scale=1");
  expect(SHELL_VIEWPORT).toContain("viewport-fit=cover");
});

test("in a plain browser the viewport is left alone so pinch zoom still works", () => {
  const meta = withMeta();
  expect(pinShellViewport()).toBe(false);
  expect(meta.getAttribute("content")).toBe(WEB_VIEWPORT);
});
