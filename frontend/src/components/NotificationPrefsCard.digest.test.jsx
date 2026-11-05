import React from "react";
import { render, screen } from "@testing-library/react";
import NotificationPrefsCard from "./NotificationPrefsCard";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("./onboarding/OperationalRecoveryStatus", () => ({ __esModule: true, default: () => null }));
jest.mock("../hooks/useNotificationSettings", () => {
  const settings = { form: { digest_enabled: true, inbox_rules: {}, email_rules: {} }, setForm: () => {}, loaded: true, loadError: "",
    editor: { busy: false, locked: false, recovery: {} } };
  return { __esModule: true, default: () => settings };
});

// Anyone the digest can reach can stop it from this screen (founder, 4 Nov 2026: adult owners of any role get it).
test.each([["trainer", "If you own a horse"], ["parent", "a child you're guardian for does"], ["horse_owner", "your horse's care"]])(
  "a %s can pause the digest, and a guardian among them is told a pause can reach a child", (role, words) => {
    mockUser = { id: "u", role, minor_status: "adult" };
    render(<NotificationPrefsCard />);
    expect(screen.getByTestId("toggle-digest-enabled")).toBeInTheDocument();
    expect(screen.getByText(new RegExp(words))).toBeInTheDocument();
    expect(screen.getByText(/can also hold their copy when no other guardian is getting one/)).toBeInTheDocument();
  });

test("a minor who owns a horse is told a pause is theirs alone", () => {
  mockUser = { id: "u", role: "horse_owner", minor_status: "minor_13_to_17" };
  render(<NotificationPrefsCard />);
  expect(screen.getByText(/It doesn't change your guardian's/)).toBeInTheDocument();
  expect(screen.queryByText(/Pause both anytime/)).toBeNull();
});

test("a minor's account isn't offered it", () => {
  mockUser = { id: "u", role: "rider", minor_status: "minor_13_to_17" };
  render(<NotificationPrefsCard />);
  expect(screen.queryByTestId("toggle-digest-enabled")).toBeNull();
});
