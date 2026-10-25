import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import AppShell from "./AppShell";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ loading: false, user: { id: "synthetic", role: "trainer", full_name: "Trainer" } }) }));
jest.mock("./Sidebar", () => () => <aside>Sidebar</aside>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({ api: { get: jest.fn() },
  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
  activeBarn: { get: () => null },
}));
jest.mock("../lib/roleNavigation", () => ({ getRoleNavigation: () => [{ items: [{ label: "AI Assistant", to: "/ai-automation" }] }] }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
beforeEach(() => jest.clearAllMocks());
test("entity search failure does not hide an authorized page result", async () => {
  api.get.mockRejectedValue(new Error("not authorized"));
  render(<MemoryRouter><AppShell /><Location /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "AI" } });
  expect(await screen.findByTestId("global-search-unavailable")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /AI Assistant/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
});
test("partial entity results remain usable and report failed sources", async () => {
  api.get.mockImplementation((path) => path === "/horses" ? Promise.resolve({ data: [{ id: "h1", name: "Daisy" }] }) : Promise.reject(new Error("unavailable")));
  render(<MemoryRouter><AppShell /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Dai" } });
  expect(await screen.findByRole("button", { name: /Daisy/ })).toBeInTheDocument();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
});
