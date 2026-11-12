// A notice from another barn the reader belongs to opens in that barn (3 Nov 2026).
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
const member = { id: "m", role: "barn_manager", barn_id: "home", barns: [{ barn_id: "home", role: "rider", home: true }, { barn_id: "second", role: "barn_manager" }] };
const notice = (extra) => ({ id: "n1", event_type: "care.missed", summary: "Missed", title: "Second Barn: 1 care task missed", link: "/today", link_label: "Open today", ...extra });

async function openBell(item) {
  api.get.mockResolvedValue({ data: { items: [item] } }); api.post.mockResolvedValue({ data: {} });
  render(<MemoryRouter><NotificationsBell /><LocationProof /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
}

beforeEach(() => { jest.clearAllMocks(); activeBarn.clear(); useAuth.mockReturnValue({ user: member }); activateBarnContext.mockResolvedValue(true); });

test("the row opens the notice's barn at its link", async () => {
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await waitFor(() => expect(activateBarnContext).toHaveBeenCalledWith("second", "/today"));
  expect(screen.getByTestId("target-location")).not.toHaveTextContent("/today");
  expect(api.post.mock.calls.map(([url]) => url)).toEqual(["/notifications/n1/read"]);
});

test("the nested link does the same", async () => {
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByRole("link", { name: "Open today" }));
  await waitFor(() => expect(activateBarnContext).toHaveBeenCalledWith("second", "/today"));
});

test("the read is sent and answered before the page reloads into the barn", async () => {
  const order = [];
  api.post.mockImplementation(async () => { order.push("read"); return { data: {} }; });
  activateBarnContext.mockImplementation(async () => { order.push("switch"); return true; });
  api.get.mockResolvedValue({ data: { items: [notice({ barn_id: "second" })] } });
  render(<MemoryRouter><NotificationsBell /><LocationProof /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await waitFor(() => expect(order).toEqual(["read", "switch"]));
});

test("a modified click on the link leaves a new tab to the browser", async () => {
  await openBell(notice({ barn_id: "second" }));
  const link = await screen.findByRole("link", { name: "Open today" });
  link.addEventListener("click", (e) => e.preventDefault());   // jsdom can't open a tab
  fireEvent.click(link, { ctrlKey: true });
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();   // it opens in the current barn, so the notice stays unread
});

test("the barn's name, carried in the summary, is on the row", async () => {
  await openBell(notice({ barn_id: "second", summary: "Second Barn: Evening feed. Open Today to acknowledge it." }));
  expect(await screen.findByText(/Second Barn: Evening feed/)).toBeInTheDocument();
});

test("a notice from the barn being worked in, or one with no barn, just navigates", async () => {
  activeBarn.set("second");
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(screen.getByTestId("target-location")).toHaveTextContent("/today");
});

test("a barn the reader doesn't belong to is never switched to", async () => {
  await openBell(notice({ barn_id: "elsewhere" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  expect(activateBarnContext).not.toHaveBeenCalled();
  expect(screen.getByTestId("target-location")).toHaveTextContent("/today");
});

test("unfinished work that blocks the switch is said, and nothing navigates", async () => {
  activateBarnContext.mockRejectedValue(new Error("private recovery"));
  await openBell(notice({ barn_id: "second" }));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Your unfinished work needs attention before switching workspaces."));
  expect(screen.getByTestId("target-location")).not.toHaveTextContent("/today");
});
