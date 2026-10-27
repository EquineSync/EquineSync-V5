import { registerPlugin } from "@capacitor/core";
import { nativePlatform } from "../lib/nativeShell";
import { activeBarn, sessionIdentity, tokens } from "../lib/api";
import { startVoiceSessionSync } from "./voiceSession";

const mockPlugin = { setSession: jest.fn(), clearSession: jest.fn() };
jest.mock("@capacitor/core", () => ({ registerPlugin: jest.fn() }));
jest.mock("../lib/nativeShell", () => ({ nativePlatform: jest.fn(() => "ios") }));

let stops = [];
const start = () => { const stop = startVoiceSessionSync(); stops.push(stop); return stop; };
beforeEach(() => {
  // CRA's jest resets mock implementations before each test; set them here.
  registerPlugin.mockImplementation(() => mockPlugin);
  mockPlugin.setSession.mockImplementation(() => Promise.resolve());
  mockPlugin.clearSession.mockImplementation(() => Promise.resolve());
  localStorage.clear();
  sessionIdentity.set(null);
  nativePlatform.mockReturnValue("ios");
});
afterEach(() => { stops.forEach((stop) => stop()); stops = []; jest.clearAllMocks(); });

test("a signed-in person's session is copied, barn switches update it, sign-out clears it", () => {
  start();
  tokens.set({ token: "access-1", refresh_token: "refresh-1" });
  sessionIdentity.set({ id: "u1", barn_id: "barn-a" });
  expect(mockPlugin.setSession).toHaveBeenLastCalledWith(expect.objectContaining({ token: "access-1", userId: "u1", barnId: "barn-a" }));
  expect(JSON.stringify(mockPlugin.setSession.mock.calls)).not.toContain("refresh-1");
  activeBarn.set("barn-b");
  expect(mockPlugin.setSession).toHaveBeenLastCalledWith(expect.objectContaining({ barnId: "barn-b" }));
  const calls = mockPlugin.setSession.mock.calls.length;
  activeBarn.set("barn-b"); // no change, no call
  expect(mockPlugin.setSession.mock.calls.length).toBe(calls);
  sessionIdentity.set(null);
  expect(mockPlugin.clearSession).toHaveBeenCalled();
});

test("stale credentials are never copied", () => {
  start();
  tokens.set({ token: "access-1", refresh_token: "refresh-1" });
  sessionIdentity.set({ id: "u1", barn_id: "barn-a" });
  localStorage.setItem("equine_token", "someone-else"); // storage changed underneath
  activeBarn.set("barn-c");
  expect(mockPlugin.clearSession).toHaveBeenCalled();
});

test("nothing runs outside the iOS shell", () => {
  nativePlatform.mockReturnValue("web");
  start();
  tokens.set({ token: "access-1", refresh_token: "refresh-1" });
  sessionIdentity.set({ id: "u1", barn_id: "barn-a" });
  expect(registerPlugin).not.toHaveBeenCalled();
});
