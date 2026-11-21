// Founder, 10 Nov 2026: an owner who must pay first has no product reads, so the shell mounts no bell and no ages
// prompt (each would be refused 402 on every page, settings included).
import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("./MissingAgesPrompt", () => () => <div>Ages prompt</div>);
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

function open(paymentRequired) {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "owner", role: "horse_owner", full_name: "Synthetic owner", barn_id: "acct_owner_owner",
    onboarding_completed: true, payment_required: paymentRequired,
  } });
  return render(<MemoryRouter initialEntries={["/settings"]}><AppShell /></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("unavailable"));
});
afterEach(cleanup);

test("an owner who must pay first gets no bell and no ages prompt", () => {
  open(true);
  expect(screen.queryByText("Notifications")).toBeNull();
  expect(screen.queryByText("Ages prompt")).toBeNull();
});

test("everyone else keeps them", () => {
  open(false);
  expect(screen.getByText("Notifications")).toBeInTheDocument();
  expect(screen.getByText("Ages prompt")).toBeInTheDocument();
});
