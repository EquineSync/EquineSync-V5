import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import BarnSwitcher, { activateBarnContext } from "./BarnSwitcher";
import { activeBarn } from "../lib/api";
import { registerRecoveryLifecycle, setRecoveryLeaveHandler } from "../lib/recoveryLifecycle";

const user = { barns: [
  { barn_id: "barn-home", name: "EquineSync", role: "admin", home: true, active: true },
  { barn_id: "acct_owner_x", name: "Rian Ray", role: "horse_owner", home: false, active: false },
] };

beforeEach(() => { activeBarn.clear(); delete window.location; window.location = { assign: jest.fn() }; });

test("choosing the other barn stores it and reloads through the dashboard resolver", async () => {
  render(<BarnSwitcher user={user} />);
  fireEvent.change(screen.getByTestId("barn-switcher-select"), { target: { value: "acct_owner_x" } });
  await waitFor(() => expect(activeBarn.get()).toBe("acct_owner_x"));
  expect(window.location.assign).toHaveBeenCalledWith("/dashboard");
});

test("choosing the home barn stores it too, so the choice is explicit", async () => {
  const u = { barns: user.barns.map((b) => ({ ...b, active: !b.active })) };
  render(<BarnSwitcher user={u} />);
  fireEvent.change(screen.getByTestId("barn-switcher-select"), { target: { value: "barn-home" } });
  await waitFor(() => expect(activeBarn.get()).toBe("barn-home"));
  expect(window.location.assign).toHaveBeenCalledWith("/dashboard");
});

test("one barn shows no switcher", () => {
  const { container } = render(<BarnSwitcher user={{ barns: [user.barns[0]] }} />);
  expect(container).toBeEmptyDOMElement();
});

test("a failed local seal keeps the active workspace and shows the reason", async () => {
  const unregister = registerRecoveryLifecycle({ seal: async () => false });
  try {
    render(<BarnSwitcher user={user} />);
    fireEvent.change(screen.getByTestId("barn-switcher-select"), { target: { value: "acct_owner_x" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("unfinished work needs attention");
    expect(activeBarn.get()).toBeNull();
    expect(window.location.assign).not.toHaveBeenCalled();
  } finally { unregister(); }
});

test("staying in the recovery dialog does not change context", async () => {
  const cleanup = setRecoveryLeaveHandler(() => Promise.resolve(false));
  try {
    render(<BarnSwitcher user={user} />);
    fireEvent.change(screen.getByTestId("barn-switcher-select"), { target: { value: "acct_owner_x" } });
    await waitFor(() => expect(activeBarn.get()).toBeNull());
    expect(window.location.assign).not.toHaveBeenCalled();
  } finally { cleanup(); }
});

describe("activateBarnContext's target", () => {
  test.each([["/today", "/today"], ["/horses/h1?tab=identity", "/horses/h1?tab=identity"], [undefined, "/dashboard"],
    ["https://evil.example/x", "/dashboard"], ["//evil.example", "/dashboard"], ["/\\evil.example", "/dashboard"],
    ["/\t/evil.example", "/dashboard"], ["/\n/evil.example", "/dashboard"], ["/\r/evil.example", "/dashboard"], ["/\t\\evil.example", "/dashboard"],
    ["javascript:alert(1)", "/dashboard"], ["", "/dashboard"]])("%s lands on %s", async (path, landing) => {
    await activateBarnContext("barn_b", path);
    expect(window.location.assign).toHaveBeenCalledWith(landing);
  });
});
