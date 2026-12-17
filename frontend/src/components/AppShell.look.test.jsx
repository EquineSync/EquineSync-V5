// The shell puts the person's look on the page while it is on screen, and takes it off with it, so sign-in, the public
// site and the admin portal (none of which is inside the shell) never show one.
import React from "react";
import { act, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./Sidebar", () => () => <nav />);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: { get: () => null, version: () => 1, credentialsCurrent: () => true },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

beforeEach(() => { api.get.mockRejectedValue(new Error("offline")); });

const signIn = (app_look) => useAuth.mockReturnValue({ loading: false, user: {
  id: "actor", role: "barn_manager", full_name: "Synthetic actor", barn_id: "barn-a", app_look } });
const shell = () => <MemoryRouter initialEntries={["/dashboard/manager"]}><AppShell /></MemoryRouter>;
const look = () => document.documentElement.getAttribute("data-look");

test("the look follows the account and leaves with the shell", async () => {
  signIn(undefined);
  const { rerender, unmount } = render(shell());
  await act(async () => {});
  expect(look()).toBe("blue-grey");
  signIn("lagoon");
  await act(async () => { rerender(shell()); });
  expect(look()).toBe("lagoon");
  await act(async () => { unmount(); });
  expect(look()).toBeNull();
});
