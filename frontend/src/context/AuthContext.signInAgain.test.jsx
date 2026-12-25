// FF-39-R009: reporting a device lost needs a recent sign-in that used the account's second factor. A remembered
// device skips the code, so after "Sign In Again" the next sign-in on this tab leaves the remembered device out and
// the code is asked. Runs the real AuthContext, api.js and deviceClear.js.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import { askForCodeAtNextSignIn } from "../lib/deviceClear";

jest.mock("../native/voiceSession", () => ({ startVoiceSessionSync: () => () => {} }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const REMEMBERED = "equine_mfa_device";
let auth, bodies, replies, originalAdapter;
function Proof() { auth = useAuth(); return <p>{auth.loading ? "loading" : auth.user ? "in" : "out"}</p>; }
const reply = (config, data) => ({ data, status: 200, statusText: "OK", headers: {}, config });
const refused = (config) => Object.assign(new Error("Request failed with status code 401"), {
  isAxiosError: true, config, response: { status: 401, data: { detail: "Invalid email or password" }, headers: {}, config } });

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  localStorage.setItem(REMEMBERED, "remembered-device");
  bodies = []; replies = [];
  originalAdapter = api.defaults.adapter;
  api.defaults.adapter = async (config) => {
    if (config.url !== "/auth/login") throw new Error(`unexpected ${config.url}`);
    bodies.push(JSON.parse(config.data));
    const next = replies.shift() || "challenge";
    if (next === "refused") throw refused(config);
    return reply(config, { mfa_required: true, challenge: `challenge-${bodies.length}` });
  };
});
afterEach(() => { api.defaults.adapter = originalAdapter; });

const started = async () => { render(<AuthProvider><Proof /></AuthProvider>); await screen.findByText("out"); };
const signIn = () => act(async () => { await auth.login("casey@example.test", "pw").catch(() => {}); });

test("without a request, a remembered device is sent as before", async () => {
  await started();
  await signIn();
  expect(bodies[0].device_token).toBe("remembered-device");
});

test("after Sign In Again, the next sign-in leaves the remembered device out, once", async () => {
  askForCodeAtNextSignIn();
  await started();
  await signIn();
  expect(bodies[0]).not.toHaveProperty("device_token");
  await signIn();
  expect(bodies[1].device_token).toBe("remembered-device");
});

test("a sign-in that fails keeps the request for the next try", async () => {
  askForCodeAtNextSignIn();
  replies = ["refused"];
  await started();
  await signIn();
  await signIn();
  expect(bodies.map((b) => b.device_token)).toEqual([undefined, undefined]);
  expect(localStorage.getItem(REMEMBERED)).toBe("remembered-device");
});
