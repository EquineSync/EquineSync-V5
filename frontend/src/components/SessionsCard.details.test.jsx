// FF-03-R003 (IDENTITY_FEATURES=session_details): each signed-in device also says when it signed in, how, and when it
// signs out if it isn't used, from what GET /auth/devices serves. A device the server says nothing more about (the
// switch off) reads as before, and a platform role holder's device gives no end date.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../lib/api", () => ({
  api: { post: jest.fn(), get: jest.fn() },
  tokens: { getRefresh: () => "refresh-here" },
  fmtDateTime: (value) => `[${value}]`,
  fmtDate: (value) => `<${value}>`,
}));
jest.mock("../lib/deviceClear", () => ({ tokenHint: jest.fn(), askForCodeAtNextSignIn: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ logout: jest.fn() }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { tokenHint } from "../lib/deviceClear";
import SessionsCard from "./SessionsCard";

const device = (id, more = {}) => ({ id, label: "Chrome on Mac", active_at: "2026-12-24T04:00:00Z", hint: id, ...more });
const show = async (devices) => {
  api.get.mockResolvedValue({ data: { devices, clearing: [] } });
  render(<SessionsCard />);
  await screen.findByTestId(`sessions-device-${devices[0].id}`);
};
const details = (id) => screen.queryByTestId(`sessions-device-details-${id}`);

beforeEach(() => { tokenHint.mockResolvedValue("zzzz"); });

test("a device the server says nothing more about reads as before", async () => {
  await show([device("d-plain")]);
  expect(details("d-plain")).not.toBeInTheDocument();
});

test("a device says when and how it signed in, and when it signs out if it isn't used", async () => {
  await show([device("d-1", { signed_in_at: "T1", signed_in_with: ["pwd", "otp"], ends_at: "E1" })]);
  expect(details("d-1")).toHaveTextContent(
    "Signed in [T1] with a password and a code. Signs out on <E1> unless it's used before then.");
});

test.each([
  [["google"], "Signed in [T1] with Google."],
  [["pwd", "recovery"], "Signed in [T1] with a password and a recovery code."],
  [["google", "device"], "Signed in [T1] with Google, on a remembered device."],
  [[], "Signed in [T1]."],
  [["otp"], "Signed in [T1]."],
])("the methods %p read as words", async (factors, words) => {
  await show([device("d-m", { signed_in_at: "T1", signed_in_with: factors })]);
  expect(details("d-m")).toHaveTextContent(words);
});

test("a device with no end date, as a platform role holder's, says nothing about signing out", async () => {
  await show([device("d-staff", { signed_in_at: "T1", signed_in_with: ["pwd", "otp"] })]);
  expect(details("d-staff")).toHaveTextContent("Signed in [T1] with a password and a code.");
  expect(details("d-staff")).not.toHaveTextContent("Signs out");
});
