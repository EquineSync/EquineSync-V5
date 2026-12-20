// A notice from another barn the reader belongs to opens in that barn (3 Nov 2026), after the reader confirms the
// switch (FF-01-R005, Shell SHELL-REQ-003; lead ruling 22 Nov 2026: "A notice from another barn asks "Switch to
// <barn>?" before switching ... Cancel leaves you where you were.").
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft",()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
jest.mock("./BarnSwitcher", () => ({ ...jest.requireActual("./BarnSwitcher"), activateBarnContext: jest.fn() }));
import { toast } from "sonner";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { activateBarnContext } from "./BarnSwitcher";
import NotificationsBell from "./NotificationsBell";

function LocationProof() { const location = useLocation(); return <div data-testid="target-location">{location.pathname}</div>; }
const member = { id: "m", role: "barn_manager", barn_id: "home", barns: [
  { barn_id: "home", name: "Home Barn", role: "rider", home: true },
  { barn_id: "second", name: "Second Barn", role: "barn_manager" },
] };
const notice = (extra) => ({ id: "n1", event_type: "care.missed", summary: "Missed", title: "Second Barn: 1 care task missed", link: "/today", link_label: "Open Today's Tasks", ...extra });

async function openBell(item) {
  api.get.mockResolvedValue({ data: { items: [item] } }); api.post.mockResolvedValue({ data: {} });
  render(<MemoryRouter><NotificationsBell /><LocationProof /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
}
const confirmSwitch = async () => userEvent.click(await screen.findByRole("button", { name: "Switch to Second Barn" }));

beforeEach(() => { jest.clearAllMocks(); activeBarn.clear(); useAuth.mockReturnValue({ user: member }); activateBarnContext.mockResolvedValue(true); });

test("a notice from another barn asks first, naming both barns, before anything is read or switched", async () => {
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  const dialog = await screen.findByRole("alertdialog", { name: "Switch to Second Barn?" });
  expect(dialog).toHaveTextContent("You're working in Home Barn. This notice is about Second Barn, so it opens there.");
  // The safe choice has focus: staying where you are.
  await waitFor(() => expect(screen.getByRole("button", { name: "Stay in Home Barn" })).toHaveFocus());
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("target-location").textContent).toBe("/");
  // The notice list has closed behind the question.
  expect(screen.queryByTestId("notifications-panel")).not.toBeInTheDocument();
});

const openers = {
  row: async () => userEvent.click(await screen.findByTestId("notification-n1")),
  link: async () => userEvent.click(await screen.findByRole("link", { name: "Open Today's Tasks" })),
};
const leaves = {
  Stay: async () => userEvent.click(await screen.findByRole("button", { name: "Stay in Home Barn" })),
  Escape: async () => { await screen.findByRole("alertdialog"); await userEvent.keyboard("{Escape}"); },
};
test.each([["row", "Stay"], ["row", "Escape"], ["link", "Stay"], ["link", "Escape"]])(
  "from the %s, %s leaves you where you were: nothing is read, switched or opened, and focus is back on the bell", async (from, how) => {
    await openBell(notice({ barn_id: "second" }));
    await openers[from]();
    await leaves[how]();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(activateBarnContext).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByTestId("target-location").textContent).toBe("/");
    await waitFor(() => expect(screen.getByLabelText("Notifications")).toHaveFocus());
  });

test("confirming opens the notice's barn at its link", async () => {
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await confirmSwitch();
  await waitFor(() => expect(activateBarnContext).toHaveBeenCalledWith("second", "/today"));
  expect(screen.getByTestId("target-location")).not.toHaveTextContent("/today");
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/notifications/n1/read"]);
});

test("the nested link asks the same way, then does the same", async () => {
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByRole("link", { name: "Open Today's Tasks" }));
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  await confirmSwitch();
  await waitFor(() => expect(activateBarnContext).toHaveBeenCalledWith("second", "/today"));
});

test("once confirmed, the read is sent and answered before the page reloads into the barn", async () => {
  const order = [];
  api.post.mockImplementation(async () => { order.push("read"); return { data: {} }; });
  activateBarnContext.mockImplementation(async () => { order.push("switch"); return true; });
  api.get.mockResolvedValue({ data: { items: [notice({ barn_id: "second" })] } });
  render(<MemoryRouter><NotificationsBell /><LocationProof /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(order).toEqual([]);
  await confirmSwitch();
  await waitFor(() => expect(order).toEqual(["read", "switch"]));
});

test("barns with no names on file still ask, in plain words", async () => {
  useAuth.mockReturnValue({ user: { ...member, barns: member.barns.map(({ name, ...barn }) => barn) } });
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  const dialog = await screen.findByRole("alertdialog", { name: "Switch barns to open this notice?" });
  expect(dialog).toHaveTextContent("You're working in your current barn. This notice is about another barn you belong to, so it opens there.");
  await userEvent.click(screen.getByRole("button", { name: "Switch barns" }));
  await waitFor(() => expect(activateBarnContext).toHaveBeenCalledWith("second", "/today"));
});

test("working in a third barn, the question names that barn, not the home barn", async () => {
  activeBarn.set("third");
  useAuth.mockReturnValue({ user: { ...member, barn_id: "third", barn_name: "Home Barn",
    barns: [...member.barns, { barn_id: "third", name: "Third Barn", role: "barn_manager", active: true }] } });
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(await screen.findByRole("alertdialog", { name: "Switch to Second Barn?" })).toHaveTextContent("You're working in Third Barn.");
  expect(screen.getByRole("button", { name: "Stay in Third Barn" })).toBeInTheDocument();
});

test("an active barn with no name is never given the home barn's name", async () => {
  activeBarn.set("third");
  useAuth.mockReturnValue({ user: { ...member, barn_id: "third", barn_name: "Home Barn",
    barns: [...member.barns, { barn_id: "third", role: "barn_manager", active: true }] } });
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  const dialog = await screen.findByRole("alertdialog", { name: "Switch to Second Barn?" });
  expect(dialog).toHaveTextContent("You're working in your current barn.");
  expect(dialog).not.toHaveTextContent("Home Barn");
  expect(screen.getByRole("button", { name: "Stay here" })).toBeInTheDocument();
});

test("in the home barn with no name on the list, the account's barn name is used", async () => {
  useAuth.mockReturnValue({ user: { ...member, barn_name: "Home Barn", barns: [{ barn_id: "home", role: "rider", home: true }, member.barns[1]] } });
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(await screen.findByRole("alertdialog", { name: "Switch to Second Barn?" })).toHaveTextContent("You're working in Home Barn.");
});

test("a modified click on the link leaves a new tab to the browser", async () => {
  await openBell(notice({ barn_id: "second" }));
  const link = await screen.findByRole("link", { name: "Open Today's Tasks" });
  link.addEventListener("click", (e) => e.preventDefault());   // jsdom can't open a tab
  fireEvent.click(link, { ctrlKey: true });
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();   // it opens in the current barn, so the notice stays unread
});

test("the barn's name, carried in the summary, is on the row", async () => {
  await openBell(notice({ barn_id: "second", summary: "Second Barn: Evening feed. Open Today's Tasks to acknowledge it." }));
  expect(await screen.findByText(/Second Barn: Evening feed/)).toBeInTheDocument();
});

test("a notice from the barn being worked in, or one with no barn, just navigates, with nothing to confirm", async () => {
  activeBarn.set("second");
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(screen.getByTestId("target-location")).toHaveTextContent("/today");
});

test("a barn the reader doesn't belong to is never offered or switched to", async () => {
  await openBell(notice({ barn_id: "elsewhere" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(screen.getByTestId("target-location")).toHaveTextContent("/today");
});

test("unfinished work that blocks a confirmed switch is said, and nothing navigates", async () => {
  activateBarnContext.mockRejectedValue(new Error("private recovery"));
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await confirmSwitch();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Your unfinished work needs attention before switching workspaces."));
  expect(screen.getByTestId("target-location")).not.toHaveTextContent("/today");
});
