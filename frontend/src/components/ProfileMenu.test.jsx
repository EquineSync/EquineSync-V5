import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import { toast } from "sonner";
import ProfileMenu from "./ProfileMenu";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { requestRecoveryLeave } from "../lib/recoveryLifecycle";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ activeBarn: { get: jest.fn(), set: jest.fn() } }));
const member = { id: "u1", full_name: "Zoe Rider", role: "horse_owner", barn_name: "Home Barn" };
const barns = [
  { barn_id: "home", role: "horse_owner", name: "Home Barn", home: true, active: true },
  { barn_id: "second", role: "trainer", name: "Training Barn" },
];
let auth;
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const show = (props = {}) => render(<MemoryRouter initialEntries={["/horses"]}><ProfileMenu {...props} /><Location /></MemoryRouter>);
beforeAll(() => {
  window.PointerEvent = MouseEvent;
  HTMLElement.prototype.hasPointerCapture = () => false;
  HTMLElement.prototype.setPointerCapture = () => {};
  HTMLElement.prototype.releasePointerCapture = () => {};
  HTMLElement.prototype.scrollIntoView = () => {};
});
beforeEach(() => {
  jest.clearAllMocks();
  window.matchMedia = jest.fn(() => ({ matches: false, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  auth = { user: member, logout: jest.fn().mockResolvedValue(), refreshMe: jest.fn().mockResolvedValue({ ...member, barns }) };
  useAuth.mockImplementation(() => auth);
  delete window.location;
  window.location = { assign: jest.fn() };
});
async function openMenu() {
  const interaction = userEvent.setup();
  await interaction.click(screen.getByRole("button", { name: "Open profile menu" }));
  return interaction;
}
test("six distinct approved destinations and Dashboard resolved for the active role", async () => {
  show(); await openMenu();
  expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Dashboard", "My Profile", "Account", "Settings", "Help & Support", "Sign out"]);
  for (const [name, path] of [["Dashboard", "/dashboard/owner"], ["My Profile", "/profile"], ["Account", "/account"], ["Settings", "/settings"], ["Help & Support", "/support"]]) expect(screen.getByRole("menuitem", { name })).toHaveAttribute("href", path);
  expect(screen.getByText(/Active context:/)).toHaveTextContent("Home Barn · horse owner");
  expect(screen.queryByText("Switch role/facility")).not.toBeInTheDocument();
});
test("compact trigger opens the same destinations and closes drawer on navigation", async () => {
  const onNavigate = jest.fn(); show({ compact: true, onNavigate });
  expect(screen.getByTestId("mobile-profile-menu-trigger")).toHaveAccessibleName("Open profile menu");
  const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "My Profile" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/profile");
  expect(onNavigate).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
});
test("keyboard opens, moves and Escape returns focus", async () => {
  show(); const interaction = userEvent.setup();
  const trigger = screen.getByRole("button", { name: "Open profile menu" }); trigger.focus();
  await interaction.keyboard("{Enter}");
  await waitFor(() => expect(screen.getByRole("menuitem", { name: "Dashboard" })).toHaveFocus());
  await interaction.keyboard("{ArrowDown}");
  expect(screen.getByRole("menuitem", { name: "My Profile" })).toHaveFocus();
  await interaction.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
});
test("sign out waits for session cleanup", async () => {
  let finish; auth.logout.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  show(); const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect(auth.logout).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("location")).toHaveTextContent("/horses");
  await act(async () => finish());
  expect(screen.getByTestId("location")).toHaveTextContent("/login");
});
test("failed sign out stays in place and reports error", async () => {
  auth.logout.mockRejectedValue(new Error("cleanup failed")); show();
  const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses");
  expect(toast.error).toHaveBeenCalledWith("Could not sign out. Please try again.");
});
test.each(["Save draft", "Stay"])("sign-out recovery dialog accepts %s after closing the profile menu", async (choice) => {
  let unfinished = true;
  const flush = jest.fn().mockResolvedValue(true);
  const endSession = jest.fn(async () => { unfinished = false; return true; });
  auth.logout.mockImplementation(() => requestRecoveryLeave(endSession));
  function UnfinishedEditor() {
    const recovery = useInputRecovery();
    React.useEffect(() => recovery.register("signout-form", {
      label: "Invoice", dirty: () => unfinished, flush,
      submit: jest.fn().mockResolvedValue(false), discard: jest.fn(),
    }), [recovery]);
    return <input aria-label="Unfinished invoice" defaultValue="Preserve this input" />;
  }
  render(<MemoryRouter initialEntries={["/billing"]}><InputRecoveryProvider>
    <ProfileMenu /><UnfinishedEditor /><Location />
  </InputRecoveryProvider></MemoryRouter>);
  const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "Sign out" }));
  expect(await screen.findByRole("alertdialog")).toBeVisible();
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  await interaction.click(screen.getByRole("button", { name: choice, exact: true }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  expect(screen.getByRole("textbox", { name: "Unfinished invoice" })).toHaveValue("Preserve this input");
  if (choice === "Save draft") {
    expect(flush).toHaveBeenCalledTimes(1); expect(endSession).toHaveBeenCalledTimes(1);
    // Sign-in navigation follows endSession's promise, so it can land after the dialog has closed.
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/login"));
  } else {
    expect(flush).not.toHaveBeenCalled(); expect(endSession).not.toHaveBeenCalled();
    expect(screen.getByTestId("location")).toHaveTextContent("/billing");
    expect(screen.getByRole("button", { name: "Open profile menu" })).toBeEnabled();
  }
});
async function chooseSecondContext() {
  auth.user = { ...member, barns }; show();
  const interaction = await openMenu();
  act(() => screen.getByRole("menuitem", { name: "Switch role/facility" }).focus());
  await interaction.keyboard("{ArrowRight}");
  const choice = await screen.findByRole("menuitemradio", { name: "Training Barn trainer" });
  act(() => choice.focus());
  await interaction.keyboard("{Enter}");
}
test("switch refreshes authorized membership before persisting", async () => {
  await chooseSecondContext();
  await waitFor(() => expect(activeBarn.set).toHaveBeenCalledWith("second"));
  expect(auth.refreshMe).toHaveBeenCalledTimes(1);
  expect(window.location.assign).toHaveBeenCalledWith("/dashboard");
});
test("revoked membership cannot persist a stale context", async () => {
  auth.refreshMe.mockResolvedValue({ ...member, barns: [barns[0]] });
  await chooseSecondContext();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("no longer available")));
  expect(activeBarn.set).not.toHaveBeenCalled(); expect(window.location.assign).not.toHaveBeenCalled();
});
test("failed membership refresh does not imply revocation or change context", async () => {
  auth.refreshMe.mockResolvedValue(null);
  await chooseSecondContext();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Could not verify")));
  expect(activeBarn.set).not.toHaveBeenCalled();
  expect(window.location.assign).not.toHaveBeenCalled();
});
test("pending, malformed and duplicate membership cannot create a role switch", async () => {
  auth.user = { ...member, barns: [barns[0], barns[0], { ...barns[1], membership_status: "pending_review" }, { name: "Bogus" }] };
  show(); await openMenu();
  expect(screen.queryByText("Switch role/facility")).not.toBeInTheDocument();
});

const useMobileViewport = () => {
  window.matchMedia = jest.fn(() => ({ matches: true, addEventListener: jest.fn(), removeEventListener: jest.fn() }));
  auth.user = { ...member, barns };
};

test.each([true, false])("narrow-screen context choices stay inside the original menu (compact trigger: %s)", async (compact) => {
  useMobileViewport();
  show({ compact });
  const interaction = await openMenu();
  const menu = screen.getByRole("menu");
  const switcher = screen.getByRole("menuitem", { name: "Switch role/facility" });
  expect(switcher).toHaveAttribute("aria-expanded", "false");
  await interaction.click(switcher);
  expect(switcher).toHaveAttribute("aria-expanded", "true");
  expect(screen.getAllByRole("menu")).toHaveLength(1);
  const choices = screen.getByRole("group", { name: "Available workspaces" });
  expect(menu).toContainElement(choices);
  expect(menu).toContainElement(screen.getByRole("menuitemradio", { name: "Training Barn trainer" }));
  expect(screen.getByRole("menuitemradio", { name: "Home Barn horse owner · Active" })).toHaveAttribute("aria-checked", "true");
  for (const name of ["Dashboard", "My Profile", "Account", "Settings", "Help & Support", "Sign out"]) {
    expect(menu).toContainElement(screen.getByRole("menuitem", { name }));
  }
  await interaction.click(switcher);
  expect(screen.queryByRole("menuitemradio")).not.toBeInTheDocument();
  expect(switcher).toHaveFocus();
  await interaction.keyboard("{Escape}");
  await waitFor(() => expect(screen.getByRole("button", { name: "Open profile menu" })).toHaveFocus());
});

test("mobile inline choice still refreshes authority before changing workspace", async () => {
  useMobileViewport();
  show({ compact: true });
  const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "Switch role/facility" }));
  await interaction.click(screen.getByRole("menuitemradio", { name: "Training Barn trainer" }));
  await waitFor(() => expect(activeBarn.set).toHaveBeenCalledWith("second"));
  expect(auth.refreshMe).toHaveBeenCalledTimes(1);
  expect(window.location.assign).toHaveBeenCalledWith("/dashboard");
});

test("mobile inline choice refuses a revoked membership and reopening starts collapsed", async () => {
  useMobileViewport();
  auth.refreshMe.mockResolvedValue({ ...member, barns: [barns[0]] });
  show({ compact: true });
  const interaction = await openMenu();
  await interaction.click(screen.getByRole("menuitem", { name: "Switch role/facility" }));
  await interaction.click(screen.getByRole("menuitemradio", { name: "Training Barn trainer" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("no longer available")));
  expect(activeBarn.set).not.toHaveBeenCalled();
  expect(window.location.assign).not.toHaveBeenCalled();
  await interaction.click(screen.getByRole("button", { name: "Open profile menu" }));
  expect(screen.getByRole("menuitem", { name: "Switch role/facility" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("menuitemradio")).not.toBeInTheDocument();
});
