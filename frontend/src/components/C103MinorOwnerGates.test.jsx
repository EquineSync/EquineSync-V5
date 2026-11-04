import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TransferContinuity from "./TransferContinuity";
import HorseSharingCard from "./HorseSharingCard";
import HorseMoves from "../pages/HorseMoves";
import { api } from "../lib/api";

let mockUser = { id: "m", role: "horse_owner", minor_status: "minor_13_to_17" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
// Stable between renders, as the real hooks are: these sit in effect dependencies, and a fresh object each render loops forever.
const mockEditor = { busy: false, pending: null, locked: false, disabled: false, execute: jest.fn(), error: null, read: (...args) => require("../lib/api").api.get(...args) };
const mockOperational = { capture: () => () => true, requestConfig: {} };
jest.mock("../hooks/useCareEditor", () => () => mockEditor);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockOperational }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (value) => value }));

const adult = { id: "a", role: "horse_owner", minor_status: "adult" };
const move = { id: "mv", kind: "facility", status: "awaiting_owner", horse_name: "Comet", can_answer: true, can_cancel: true };
const sharing = [{ horse_id: "h1", name: "Comet", groups: [{ key: "health", label: "Health", shared: false }] }];
const continuity = { state: "held", stages: { physical_movement: { state: "pending" }, responsibility_access: {} }, critical_items: [],
  can_start_move: true, can_retry_successor_access: true, can_reconcile: true };

function reads() {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("member-sharing") ? sharing : url === "/horse-moves" ? [move] : [] }));
}

beforeEach(() => { mockUser = { id: "m", role: "horse_owner", minor_status: "minor_13_to_17" }; reads(); });

test("C103: a minor sees a transfer's state and no action on it", () => {
  render(<TransferContinuity transfer={{ id: "t", continuity }} onChanged={() => {}} readOnly />);
  expect(screen.queryByTestId("transfer-start-move-t")).not.toBeInTheDocument();
  expect(screen.queryByTestId("transfer-retry-access-t")).not.toBeInTheDocument();
  expect(screen.queryByTestId("transfer-reconcile-t")).not.toBeInTheDocument();
});

test("C103: an adult keeps the transfer's actions", () => {
  render(<TransferContinuity transfer={{ id: "t", continuity }} onChanged={() => {}} />);
  expect(screen.getByTestId("transfer-start-move-t")).toBeInTheDocument();
  expect(screen.getByTestId("transfer-reconcile-t")).toBeInTheDocument();
});

test("C103: a minor sees what's shared and can't change it", async () => {
  render(<HorseSharingCard />);
  expect(await screen.findByTestId("horse-sharing-minor")).toBeInTheDocument();
  expect(screen.getByRole("checkbox")).toBeDisabled();
  expect(screen.queryByRole("button", { name: /save sharing/i })).not.toBeInTheDocument();
});

test("C103: an adult owner keeps the sharing form", async () => {
  mockUser = adult;
  render(<HorseSharingCard />);
  expect(await screen.findByRole("button", { name: /save sharing/i })).toBeInTheDocument();
  expect(screen.queryByTestId("horse-sharing-minor")).not.toBeInTheDocument();
});

test("C103: an explicit unknown age is refused, and an account with no age keeps the form, as the server does", async () => {
  mockUser = { ...adult, minor_status: "unknown" };
  const { unmount } = render(<HorseSharingCard />);
  expect(await screen.findByTestId("horse-sharing-minor")).toBeInTheDocument();
  unmount();
  mockUser = { id: "a", role: "rider" };
  render(<HorseSharingCard />);
  expect(await screen.findByRole("button", { name: /save sharing/i })).toBeInTheDocument();
});

test("C103: a minor sees a move, can't start one and can't answer one", async () => {
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  expect(await screen.findByTestId("horse-moves-minor")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-moves-waiting")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument();
});
