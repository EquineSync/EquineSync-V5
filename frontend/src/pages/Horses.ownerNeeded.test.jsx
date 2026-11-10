// Founder C66 (b): management sees which horses still need an owner; other readers never see the badge.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Horses from "./Horses";
import { api } from "../lib/api";

let mockRole = "barn_manager";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "synthetic-user", role: mockRole } }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("../components/UsageMeter", () => ({ UsageMeter: () => null }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("./CareLedgerTab", () => ({ VisibilityTemplateDrawer: () => null }));

function horses(list) {
  api.get.mockImplementation((path) => {
    if (path === "/horses") return Promise.resolve({ data: list });
    if (path === "/horses/owner-options") return Promise.resolve({ data: [] });
    return Promise.reject(new Error(`Unexpected API path: ${path}`));
  });
}

test("management sees owner needed on a horse with no owner, and only there", async () => {
  mockRole = "barn_manager";
  horses([{ id: "h-none", name: "Nobody's", status: "active" },
          { id: "h-owned", name: "Owned", status: "active", owner_id: "own-1" },
          { id: "h-listed", name: "Listed", status: "active", owner_user_ids: ["u-1"] }]);
  render(<MemoryRouter><Horses /></MemoryRouter>);
  expect(await screen.findByTestId("horse-owner-needed-h-none")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-owner-needed-h-owned")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-owner-needed-h-listed")).not.toBeInTheDocument();
});

test("a reader who is not management never sees the badge", async () => {
  mockRole = "horse_owner";
  horses([{ id: "h-none", name: "Nobody's", status: "active" }]);
  render(<MemoryRouter><Horses /></MemoryRouter>);
  const card = await screen.findByTestId("horse-card-h-none");
  expect(within(card).queryByText("owner needed")).not.toBeInTheDocument();
});
