import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn-a" } }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
function open(role) {
  useAuth.mockReturnValue({ user: { id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a" } });
  return render(<MemoryRouter initialEntries={["/dashboard/staff"]}><AppShell /><Location /></MemoryRouter>);
}
beforeEach(() => { jest.clearAllMocks(); api.get.mockRejectedValue(new Error("Entity search unavailable")); });

test.each(["groom", "working_student"])("%s reaches AI Drafts from the actual sidebar and page search", async (role) => {
  open(role);
  const link = screen.getByRole("link", { name: "AI Drafts" });
  expect(link).toHaveAttribute("href", "/ai-automation");
  fireEvent.click(link);
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "AI" } });
  expect(await screen.findByTestId("global-search-unavailable")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /AI Drafts/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
  expect(screen.queryByRole("link", { name: "Manage invoices" })).not.toBeInTheDocument();
});

test.each(["parent", "rider", "veterinarian", "farrier", "service_provider", "unknown"])("%s does not gain AI discovery", async (role) => {
  open(role);
  expect(screen.queryByRole("link", { name: "AI Drafts" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "AI" } });
  await screen.findByTestId("global-search-unavailable");
  expect(screen.queryByRole("button", { name: /AI Drafts/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/staff");
});
