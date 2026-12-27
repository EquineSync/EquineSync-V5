// #1587 PR 5a: with IDENTITY_FEATURES=terms_prompt on, /auth/me says where the person stands on the Terms of Service and
// Privacy Policy (terms_status). Someone with no agreement on record, or who agreed to an earlier version, sees a
// reminder that links to the page where they agree. It holds nobody.
import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell, { TERMS_BANNER_NONE, TERMS_BANNER_OLDER } from "./AppShell";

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

const CURRENT = { terms_version: "2026-09-14", privacy_version: "2026-12-15" };

function open(termsStatus) {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "actor", role: "barn_manager", full_name: "Synthetic actor", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true,
    ...(termsStatus === undefined ? {} : { terms_status: termsStatus }),
  } });
  return render(<MemoryRouter initialEntries={["/dashboard/manager"]}><AppShell /></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("unavailable"));
});
afterEach(cleanup);

test("someone with no agreement on record is reminded to read and agree", () => {
  open({ state: "none", ...CURRENT });
  const banner = screen.getByTestId("terms-banner");
  expect(TERMS_BANNER_NONE).toBe("Please read and agree to our Terms of Service and Privacy Policy.");
  expect(banner).toHaveTextContent(TERMS_BANNER_NONE);
  expect(screen.getByTestId("terms-banner-agree")).toHaveAttribute("href", "/agree");
});

test("someone who agreed to an earlier version is told they were updated", () => {
  open({ state: "older", ...CURRENT, agreed_terms_version: "2026-09-14", agreed_privacy_version: "2026-09-14" });
  const banner = screen.getByTestId("terms-banner");
  expect(TERMS_BANNER_OLDER).toBe("We've updated our Terms of Service or Privacy Policy.");
  expect(banner).toHaveTextContent(TERMS_BANNER_OLDER);
  expect(banner).toHaveTextContent("Please read and agree to the current versions.");
  expect(screen.getByTestId("terms-banner-agree")).toHaveAttribute("href", "/agree");
});

test.each([
  ["has agreed to the current versions", { state: "current", ...CURRENT }],
  ["is a child's own login", { state: "not_asked", ...CURRENT }],
  ["has no status (the switch is off)", undefined],
])("someone who %s sees no reminder", (_label, status) => {
  open(status);
  expect(screen.queryByTestId("terms-banner")).toBeNull();
});
