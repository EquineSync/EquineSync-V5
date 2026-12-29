// FF-03-R003 (2) (IDENTITY_FEATURES=session_details): the devices remembered for two-step sign-in, from what
// GET /auth/devices serves as `remembered`. With none served, the card shows no such section.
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

const device = { id: "d-1", label: "Chrome on Mac", active_at: "2026-12-24T04:00:00Z", hint: "d-1" };
const show = async (data) => {
  api.get.mockResolvedValue({ data: { devices: [device], clearing: [], ...data } });
  render(<SessionsCard />);
  await screen.findByTestId("sessions-device-d-1");
};

beforeEach(() => { tokenHint.mockResolvedValue("zzzz"); });

test("each remembered device says when it was remembered and when it asks for the code again", async () => {
  await show({ remembered: [
    { id: "r-new", label: "Safari on iPhone", remembered_at: "2026-12-26T09:00:00Z", until: "2027-01-25T09:00:00Z" },
    { id: "r-old", label: "Chrome on Mac", remembered_at: "2026-12-08T09:00:00Z", until: "2027-01-07T09:00:00Z" },
  ] });
  const section = screen.getByTestId("sessions-remembered");
  expect(section).toHaveTextContent("Remembered Devices");
  expect(section).toHaveTextContent(
    "These devices skip the two-step code when you sign in, until the date shown. Signing out everywhere forgets them.");
  expect(screen.getByTestId("sessions-remembered-r-new")).toHaveTextContent(
    "Safari on iPhoneRemembered [2026-12-26T09:00:00Z]. Asks for the code again after [2027-01-25T09:00:00Z].");   // a date and time, not a date
  expect(screen.getByTestId("sessions-remembered-r-old")).toHaveTextContent("Chrome on Mac");
  const order = [...section.querySelectorAll("li")].map((li) => li.getAttribute("data-testid"));
  expect(order).toEqual(["sessions-remembered-r-new", "sessions-remembered-r-old"]);   // as the server sent them
});

test("with the switch off, or none remembered, there is no such section", async () => {
  await show({});
  expect(screen.queryByTestId("sessions-remembered")).toBeNull();
});

test("an empty list shows no section either", async () => {
  await show({ remembered: [] });
  expect(screen.queryByTestId("sessions-remembered")).toBeNull();
});
