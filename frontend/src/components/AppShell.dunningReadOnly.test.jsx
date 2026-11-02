import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

// FF-35-R006: /auth/me carries dunning_status.read_only only while the read-only switch is on.
function open(dunningStatus, role = "barn_manager") {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true, dunning_status: dunningStatus,
  } });
  return render(<MemoryRouter initialEntries={["/dashboard/manager"]}><AppShell /></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("unavailable"));
});
afterEach(cleanup);

test("switched off, the banner keeps the day-60 wording", () => {
  open({ stage: "restricted", restricted: true });
  expect(screen.getByTestId("dunning-banner")).toHaveTextContent("Access is currently restricted for nonpayment.");
});

test("a read-only barn is told it can still view and export", () => {
  open({ stage: "warning", restricted: false, read_only: true });
  const banner = screen.getByTestId("dunning-banner");
  expect(banner).toHaveTextContent("This barn is read-only until the subscription payment is made.");
  expect(banner).toHaveTextContent("You can still view and export records");
  expect(banner).toHaveTextContent("Paying before 45 days past due avoids a $50 reinstatement fee.");
  expect(banner).not.toHaveTextContent("restricted");
});

test("once the fee is assessed the read-only banner says so", () => {
  open({ stage: "restricted", restricted: true, read_only: true });
  const banner = screen.getByTestId("dunning-banner");
  expect(banner).toHaveTextContent("A $50 reinstatement fee has been assessed.");
  expect(banner).not.toHaveTextContent("avoids");
});

test("before day 14 the banner names read-only, not restricted access", () => {
  open({ stage: "warning", restricted: false, read_only: false });
  const banner = screen.getByTestId("dunning-banner");
  expect(banner).toHaveTextContent("At 14 days past due the barn becomes read-only");
  expect(banner).not.toHaveTextContent("restricted access");
});

test("a horse owner sees no dunning banner", () => {
  open({ stage: "warning", restricted: false, read_only: true }, "horse_owner");
  expect(screen.queryByTestId("dunning-banner")).not.toBeInTheDocument();
});
