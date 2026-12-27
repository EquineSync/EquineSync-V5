import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Waitlist from "./Waitlist";
import { api } from "../lib/api";

let mockUser, mockBarn;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), patch: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => mockBarn }, fmtDate: value => value || "—" }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: ({ open }) => open ? <div role="dialog">Add Waitlist Prospect</div> : null }));
const prospect = { id: "w1", data: { client_name: "Synthetic Client", horse_name: "Juniper", status: "new", service_type: "training" } };
const view = () => <MemoryRouter><Waitlist /></MemoryRouter>;
beforeEach(() => {
  jest.clearAllMocks();
  mockBarn = "barn-1";
  mockUser = { id: "viewer", role: "working_student", barn_id: "barn-1" };
  api.get.mockResolvedValue({ data: { records: [prospect] } });
  api.patch.mockResolvedValue({ data: { ...prospect, data: { ...prospect.data, status: "contacted" } } });
  api.delete.mockResolvedValue({ data: {} });
});

test("ordinary working student can read and refresh without mutation controls", async () => {
  render(view());
  expect(await screen.findByText("Synthetic Client")).toBeInTheDocument();
  expect(screen.getByText("You have view-only access to this waitlist.")).toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-add")).not.toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-advance-w1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-archive-w1")).not.toBeInTheDocument();
  await act(async () => fireEvent.click(screen.getByTestId("waitlist-refresh")));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(api.patch).not.toHaveBeenCalled(); expect(api.delete).not.toHaveBeenCalled();
});

test("empty read-only waitlist does not offer a create action", async () => {
  api.get.mockResolvedValue({ data: { records: [] } });
  render(view());
  expect(await screen.findByText("No prospects waiting")).toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-empty-add")).not.toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test.each(["admin", "barn_manager", "trainer", "groom"])("%s retains existing prospect updates", async role => {
  mockUser = { ...mockUser, role };
  render(view());
  await screen.findByText("Synthetic Client");
  expect(screen.getByTestId("waitlist-advance-w1")).toHaveTextContent("Move to Contacted");
  await act(async () => fireEvent.click(screen.getByTestId("waitlist-advance-w1")));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/feature-modules/waitlist/records/w1", { data: { status: "contacted" } }, { _expectedUser: "viewer", _expectedBarn: "barn-1" }));
  expect(screen.getByTestId("waitlist-add")).toBeInTheDocument();
});

test("explicit current operations-write delegation is preserved", async () => {
  mockUser = { ...mockUser, delegated_capabilities: ["operations:write"] };
  render(view());
  await screen.findByText("Synthetic Client");
  expect(screen.getByTestId("waitlist-add")).toBeInTheDocument();
  expect(screen.getByTestId("waitlist-archive-w1")).toBeInTheDocument();
});

test("losing write scope closes the open create surface without submitting", async () => {
  mockUser = { ...mockUser, role: "trainer" };
  const rendered = render(view());
  await screen.findByText("Synthetic Client");
  fireEvent.click(screen.getByTestId("waitlist-add"));
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  mockUser = { ...mockUser, role: "working_student" };
  await act(async () => rendered.rerender(view()));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-add")).not.toBeInTheDocument();
  expect(api.patch).not.toHaveBeenCalled(); expect(api.delete).not.toHaveBeenCalled();
});


test.each(["facility", "account"])("late old %s read never repopulates the current workspace", async dimension => {
  let resolveOld;
  api.get.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
  const rendered = render(view());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  const expectedUser = dimension === "account" ? "other-viewer" : "viewer";
  mockBarn = "barn-2"; mockUser = { ...mockUser, id: expectedUser, barn_id: mockBarn };
  api.get.mockResolvedValue({ data: { records: [{ id: "oak", data: { client_name: "Current Oak Client", status: "new" } }] } });
  await act(async () => rendered.rerender(view()));
  expect(screen.queryByText("Synthetic Client")).not.toBeInTheDocument();
  expect(await screen.findByText("Current Oak Client")).toBeInTheDocument();
  await act(async () => resolveOld({ data: { records: [prospect] } }));
  expect(screen.queryByText("Synthetic Client")).not.toBeInTheDocument();
  expect(screen.getByText("Current Oak Client")).toBeInTheDocument();
  expect(api.get).toHaveBeenLastCalledWith("/feature-modules/waitlist", { _expectedUser: expectedUser, _expectedBarn: "barn-2" });
});

test("revocation clears records and write surfaces after a denied action", async () => {
  mockUser = { ...mockUser, role: "trainer" };
  api.patch.mockRejectedValue({ response: { status: 403 } });
  render(view()); await screen.findByText("Synthetic Client");
  await act(async () => fireEvent.click(screen.getByTestId("waitlist-advance-w1")));
  expect(await screen.findByTestId("waitlist-access-changed")).toHaveTextContent("Any saved private draft remains held");
  expect(screen.queryByText("Synthetic Client")).not.toBeInTheDocument();
  expect(screen.queryByTestId("waitlist-add")).not.toBeInTheDocument();
  expect(api.patch).toHaveBeenCalledWith("/feature-modules/waitlist/records/w1", { data: { status: "contacted" } }, { _expectedUser: "viewer", _expectedBarn: "barn-1" });
});

test("late old mutation acknowledgement cannot refresh or relabel the next workspace", async () => {
  let resolveOld;
  mockUser = { ...mockUser, role: "trainer" };
  api.patch.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
  const rendered = render(view()); await screen.findByText("Synthetic Client");
  await act(async () => fireEvent.click(screen.getByTestId("waitlist-advance-w1")));
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  mockBarn = "barn-2"; mockUser = { ...mockUser, barn_id: mockBarn };
  api.get.mockResolvedValue({ data: { records: [{ id: "oak", data: { client_name: "Current Oak Client", status: "new" } }] } });
  await act(async () => rendered.rerender(view())); await screen.findByText("Current Oak Client");
  const reads = api.get.mock.calls.length;
  await act(async () => resolveOld({ data: prospect }));
  expect(api.get).toHaveBeenCalledTimes(reads);
  expect(screen.getByText("Current Oak Client")).toBeInTheDocument();
  expect(screen.queryByText("Synthetic Client")).not.toBeInTheDocument();
});
