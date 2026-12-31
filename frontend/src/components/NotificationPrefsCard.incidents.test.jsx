import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import NotificationPrefsCard from "./NotificationPrefsCard";

// #1700 8033271430: incidents below Urgent follow each person's own switch. It's stored as
// inbox_rules["incident.reported"]: no rule saved reads as on, an empty list as off.
let mockForm;
const mockExecute = jest.fn(async () => true);
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u", role: "horse_owner", minor_status: "adult" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("./onboarding/OperationalRecoveryStatus", () => ({ __esModule: true, default: () => null }));
jest.mock("../hooks/useNotificationSettings", () => {
  const { useState } = require("react");
  return { __esModule: true, default: () => {
    const [form, setForm] = useState(mockForm);
    return { form, setForm, loaded: true, loadError: "", editor: { busy: false, disabled: false, execute: mockExecute, recovery: {} } };
  } };
});

const form = (inboxRules) => ({ inbox_enabled: true, email_enabled: true, push_enabled: false, digest_enabled: true,
  inbox_rules: inboxRules, email_rules: {} });
beforeEach(() => mockExecute.mockClear());

test("the switch is named in Title Case and says urgent and emergency incidents are sent whatever it says", () => {
  mockForm = form({});
  render(<NotificationPrefsCard />);
  expect(screen.queryByText("Other Incidents on My Horses")).toBeInTheDocument();
  expect(screen.queryByText("Urgent and emergency incidents are sent whatever this setting says.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Other Incidents on My Horses" }))
    .toBe(screen.getByTestId("toggle-incident-reported"));
});

test("with no rule saved, the switch is on", () => {
  mockForm = form({ "task.completed": ["vet"] });
  render(<NotificationPrefsCard />);
  expect(screen.getByTestId("toggle-incident-reported")).toHaveAttribute("aria-pressed", "true");
});

test("a saved empty list reads as off", () => {
  mockForm = form({ "incident.reported": [] });
  render(<NotificationPrefsCard />);
  expect(screen.getByTestId("toggle-incident-reported")).toHaveAttribute("aria-pressed", "false");
});

test.each([[["*"]], [["incident"]], ["*"]])("a saved rule of %j reads as on", (rule) => {
  mockForm = form({ "incident.reported": rule });
  render(<NotificationPrefsCard />);
  expect(screen.getByTestId("toggle-incident-reported")).toHaveAttribute("aria-pressed", "true");
});

test("turning it off saves an empty list and keeps the task rules", async () => {
  mockForm = form({ "task.completed": ["vet"] });
  render(<NotificationPrefsCard />);
  fireEvent.click(screen.getByTestId("toggle-incident-reported"));
  expect(screen.getByTestId("toggle-incident-reported")).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByTestId("save-notification-prefs"));
  expect(mockExecute).toHaveBeenCalledWith("save", expect.objectContaining({
    inbox_rules: { "task.completed": ["vet"], "incident.reported": [] } }));
});

test("turning it back on saves every category", () => {
  mockForm = form({ "incident.reported": [], "task.skipped": ["medication"] });
  render(<NotificationPrefsCard />);
  fireEvent.click(screen.getByTestId("toggle-incident-reported"));
  fireEvent.click(screen.getByTestId("save-notification-prefs"));
  expect(mockExecute).toHaveBeenCalledWith("save", expect.objectContaining({
    inbox_rules: { "task.skipped": ["medication"], "incident.reported": ["*"] } }));
});

// #2302 8128561285, ruling 4: the card reads the switch as the server does (notifications._rule_matches, with
// "incident" as the category), for every value in the server's agreement test, plus a bare number, which is off.
test.each([
  [[{}], false], [[["x"]], false], [{ a: 1 }, false], [{ "*": 1 }, true], [{ incident: 1 }, true], ["incident", true],
  ["x*", true], ["", false], [null, false], [[], false], [["*"], true], [["incident"], true], ["*", true],
  [["medication"], false], [5, false],
])("a saved rule of %j reads as the server reads it (on: %s)", (rule, on) => {
  mockForm = form({ "incident.reported": rule });
  render(<NotificationPrefsCard />);
  expect(screen.getByTestId("toggle-incident-reported")).toHaveAttribute("aria-pressed", String(on));
});
