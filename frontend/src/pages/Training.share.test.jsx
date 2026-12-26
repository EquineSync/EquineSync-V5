// FD-2026-09-18-02 (F-2): the trainer's "Share With Owner" control on the
// Training Sessions calls the share route and the page reflects the new state.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: (s) => s,
  track: jest.fn(),
}));

jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"trainer",barn_id:"barn",role:"trainer"}})}));
import { api } from "../lib/api";
import Training from "./Training";

const session = (overrides = {}) => ({
  id: "t1", horse_id: "h1", horse_name: "Valencia", date: "2026-09-17",
  discipline: "flatwork", trainer_name: "Avery Trainer", owner_visible: false, ...overrides,
});

function mockLoads(sessionRow) {
  api.get.mockImplementation((url) => {
    if (url === "/training") return Promise.resolve({ data: [sessionRow] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Valencia" }] });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: [] });
    return Promise.resolve({ data: [] });
  });
}

test("sharing a session posts owner_visible=true and the badge appears after reload", async () => {
  mockLoads(session());
  api.post.mockImplementation(() => {
    mockLoads(session({ owner_visible: true }));  // the reload after the share sees the new state
    return Promise.resolve({ data: session({ owner_visible: true }) });
  });
  render(<MemoryRouter><Training /></MemoryRouter>);

  const share = await screen.findByTestId("training-share-t1");
  expect(share).toHaveTextContent("Share With Owner");
  expect(screen.queryByText("shared with owner")).not.toBeInTheDocument();

  await userEvent.click(share);

  expect(api.post).toHaveBeenCalledWith("/training/t1/share", { owner_visible: true },expect.objectContaining({_expectedUser:"trainer",_expectedBarn:"barn"}));
  await waitFor(() => expect(screen.getByTestId("training-share-t1")).toHaveTextContent("Unshare From Owner"));
  expect(screen.getByText("shared with owner")).toBeInTheDocument();
});

test("unsharing posts owner_visible=false", async () => {
  mockLoads(session({ owner_visible: true }));
  api.post.mockResolvedValue({ data: session() });
  render(<MemoryRouter><Training /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("training-share-t1"));
  expect(api.post).toHaveBeenCalledWith("/training/t1/share", { owner_visible: false },expect.objectContaining({_expectedUser:"trainer",_expectedBarn:"barn"}));
});

test("a cancelled session offers no share control", async () => {
  mockLoads(session({ cancelled: true, status: "cancelled" }));
  render(<MemoryRouter><Training /></MemoryRouter>);
  await screen.findByTestId("training-t1");
  expect(screen.queryByTestId("training-share-t1")).not.toBeInTheDocument();
});
