import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { ROLE_GROUPS } from "../lib/permissions";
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

// Free period slice 1b: /auth/me carries free_period_read_only (true) only while FINANCE_FEATURES=free_period is on
// and the workspace's free period ended unpaid. The plan page (/billing/subscription) is role-gated
// (ROLE_GROUPS.subscriptionBilling), so the link is offered only to those who can open it.
const WORDS = "Your free period has ended. This workspace is read-only until you choose a plan.";

function open(fields, role, path = "/dashboard") {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true, ...fields,
  } });
  return render(<MemoryRouter initialEntries={[path]}><AppShell /></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("unavailable"));
});
afterEach(cleanup);

test.each(["barn_owner", "barn_manager", "trainer"])(
  "a %s who can open the plan page is told why they cannot save and offered the plan page", (role) => {
    expect(ROLE_GROUPS.subscriptionBilling).toContain(role);
    open({ free_period_read_only: true, payment_required: false }, role);
    const banner = screen.getByTestId("free-period-read-only-banner");
    expect(banner).toHaveTextContent(WORDS);
    const link = screen.getByTestId("free-period-choose-plan");
    expect(link).toHaveTextContent("Choose a plan");
    expect(link).toHaveAttribute("href", "/billing/subscription");
    expect(banner).not.toHaveTextContent("Ask the account owner");
  });

// Today the server sets the flag only for accounts that can open the plan page (a trainer or barn owner on their own
// workspace, or a barn's management), so no one is shown this branch yet. It is kept so that no one who cannot open
// the page is ever sent to it, whoever the server flags later.
test.each(["groom", "working_student"])(
  "a %s who cannot open the plan page is asked to have the account owner choose one, with no link", (role) => {
    expect(ROLE_GROUPS.subscriptionBilling).not.toContain(role);
    open({ free_period_read_only: true, payment_required: false }, role);
    const banner = screen.getByTestId("free-period-read-only-banner");
    expect(banner).toHaveTextContent(WORDS);
    expect(banner).toHaveTextContent("Ask the account owner to choose a plan.");
    expect(screen.queryByTestId("free-period-choose-plan")).not.toBeInTheDocument();
    expect(banner.querySelector("a")).toBeNull();
  });

test("with the switch off, or for anyone else, there is no free-period banner", () => {
  open({ payment_required: false }, "barn_owner");
  expect(screen.queryByTestId("free-period-read-only-banner")).not.toBeInTheDocument();
  cleanup();
  open({ free_period_read_only: false, payment_required: false }, "trainer");
  expect(screen.queryByTestId("free-period-read-only-banner")).not.toBeInTheDocument();
});

// PR F (the lead on #2136, 20 Dec 2026): the plan page says these words itself, with its own Choose a Plan button, so
// the banner is left out there and only there; its link would point at the page already open.
test.each([["/billing/subscription", false], ["/dashboard", true], ["/billing", true]])(
  "on %s the free-period banner is shown: %s", (path, shown) => {
    open({ free_period_read_only: true, payment_required: false }, "trainer", path);
    expect(Boolean(screen.queryByTestId("free-period-read-only-banner"))).toBe(shown);
  });
