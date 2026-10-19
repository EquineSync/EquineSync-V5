import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Horses from "./Horses";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "synthetic-manager", role: "barn_manager" } }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null, refresh: jest.fn() }) }));
jest.mock("../components/UsageMeter", () => ({ UsageMeter: () => null }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("./CareLedgerTab", () => ({ VisibilityTemplateDrawer: () => null }));

test.each([
  ["absent", undefined, "Not recorded"],
  ["explicitly null", null, "Not recorded"],
  ["recorded zero", 0, "0"],
  ["recorded 85", 85, "85"],
  ["recorded decimal", 92.5, "92.5"],
])("the roster shows %s wellness without inventing a score", async (kind, score, expected) => {
  const horse = { id: "synthetic-juniper", name: "Synthetic Juniper", status: "active" };
  if (kind !== "absent") horse.wellness_score = score;
  const original = { ...horse };
  api.get.mockImplementation((path) => {
    if (path === "/horses") return Promise.resolve({ data: [horse] });
    if (path === "/horses/owner-options") return Promise.resolve({ data: [] });
    return Promise.reject(new Error(`Unexpected API path: ${path}`));
  });

  render(<MemoryRouter><Horses /></MemoryRouter>);
  const card = await screen.findByTestId("horse-card-synthetic-juniper");
  expect(within(card).getByText("Wellness", { exact: true })).toBeInTheDocument();
  expect(within(card).getByText(expected, { exact: true })).toBeInTheDocument();
  if (score == null) expect(within(card).queryByText("85", { exact: true })).not.toBeInTheDocument();
  expect(card).toHaveAttribute("href", "/horses/synthetic-juniper");
  expect(horse).toEqual(original);
});
