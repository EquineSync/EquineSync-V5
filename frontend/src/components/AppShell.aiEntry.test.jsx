import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn-a" },
  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
function open(role) {
  useAuth.mockReturnValue({ loading: false, user: { id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a" } });
  return render(<MemoryRouter initialEntries={["/dashboard/staff"]}><AppShell /><Location /></MemoryRouter>);
}
const realSetTimeout = window.setTimeout;

beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("Entity search unavailable"));
});

afterEach(() => {
  try {
    cleanup();
    // Flush queued microtasks without running pending timers.
    jest.runAllTicks();
    expect(jest.getTimerCount()).toBe(0);
  } finally {
    jest.useRealTimers();
    expect(window.setTimeout).toBe(realSetTimeout);
  }
});

const searchRequests = () => api.get.mock.calls.filter(([path]) =>
  ["/horses", "/owners", "/riders"].includes(path));

async function searchAIWithRejectedEntities() {
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "AI" } });
  await act(async () => { jest.advanceTimersByTime(179); });
  expect(searchRequests()).toEqual([]);
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();

  // Settle the actual mocked rejections and Promise.allSettled state update.
  await act(async () => { jest.advanceTimersByTime(1); });
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  // Every record source failed, so the search says it could not search (FF-01-AC004).
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent(
    "Could not search horses, owners or riders. Try again.");
  expect(searchRequests()).toEqual([["/horses"], ["/owners"], ["/riders"]]);
}

test.each(["groom", "working_student"])("%s reaches AI Drafts from the actual sidebar and page search", async (role) => {
  open(role);
  const link = screen.getByRole("link", { name: "AI Drafts" });
  expect(link).toHaveAttribute("href", "/ai-automation");
  fireEvent.click(link);
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
  await searchAIWithRejectedEntities();
  fireEvent.click(screen.getByRole("button", { name: /AI Drafts/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
  expect(screen.queryByRole("link", { name: "Manage invoices" })).not.toBeInTheDocument();
});

test.each(["parent", "rider", "veterinarian", "farrier", "service_provider", "unknown"])("%s does not gain AI discovery", async (role) => {
  open(role);
  expect(screen.queryByRole("link", { name: "AI Drafts" })).not.toBeInTheDocument();
  await searchAIWithRejectedEntities();
  expect(screen.queryByRole("button", { name: /AI Drafts/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/staff");
});
