import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() },
}));

const list = "/service-openings";
const board = { id: "board1", label: "Board opening", service: "board", barn_id: "barn1", status: "open", capacity: 1, places_free: 1, places_held: 0 };
const training = { ...board, id: "training1", label: "Training opening", service: "training" };
const first = { id: "z1", opening_id: board.id, state: "waiting", contact_name: "Synthetic Zoe" };
const later = { ...first, id: "a2", contact_name: "Synthetic Ari" };
const offered = { ...first, state: "offered" };
const detailPath = list + "/" + board.id;
const offerPath = detailPath + "/interests/" + first.id + "/offer";
const scope = { _expectedUser: "staff1", _expectedBarn: board.barn_id };

beforeEach(() => {
  mockUser = { id: "staff1", role: "barn_manager", barn_id: board.barn_id };
  api.get.mockReset();
  api.post.mockReset();
});

function showPage({ lost = false, persists = true } = {}) {
  let committed = false;
  api.get.mockImplementation(async url => {
    if (url === list) return { data: { items: [board, training] } };
    if (url !== detailPath) throw new Error("Unexpected detail read");
    return { data: {
      ...board, places_held: committed ? 1 : 0, places_free: committed ? 0 : 1,
      queue: committed ? [later] : [first, later], others: committed ? [offered] : [],
    } };
  });
  api.post.mockImplementation(async url => {
    if (url !== offerPath) throw new Error("Unexpected offer target");
    committed = persists;
    if (lost) throw new Error("Lost response");
    return { data: offered };
  });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
}

async function chooseAndOffer() {
  fireEvent.click(await screen.findByRole("button", { name: "View offers for Board opening" }));
  const panel = within(await screen.findByRole("region", { name: "Offers for Board opening" }));
  expect(await panel.findByRole("button", { name: "Offer place to Synthetic Zoe" })).toBeEnabled();
  expect(panel.queryByRole("button", { name: /offer place to synthetic ari/i })).toBeNull();
  fireEvent.click(panel.getByRole("button", { name: "Offer place to Synthetic Zoe" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(offerPath, {}, scope));
  expect(api.post).toHaveBeenCalledTimes(1);
  return panel;
}

const detailReads = () => api.get.mock.calls.filter(([url]) => url === detailPath).length;

async function refresh(panel) {
  const prior = detailReads();
  fireEvent.click(panel.getByRole("button", { name: "Refresh offers" }));
  await waitFor(() => expect(detailReads()).toBe(prior + 1));
  expect(api.get).toHaveBeenLastCalledWith(detailPath, scope);
}

async function expectHeld(panel) {
  expect(await panel.findByText("Synthetic Zoe · Offered")).toBeInTheDocument();
  expect(panel.getByText("Places held: 1")).toBeInTheDocument();
  expect(panel.getByText("Places free: 0")).toBeInTheDocument();
  expect(panel.queryByRole("button", { name: /offer place to/i })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
}

test("a manager offers the available place to the first waiting contact in server order and reads back the held place", async () => {
  showPage();
  const panel = await chooseAndOffer();
  expect(await panel.findByText("Offer recorded.")).toBeInTheDocument();
  await refresh(panel);
  await expectHeld(panel);
});

test("a trainer can open training offers and has no board offer control or board detail read", async () => {
  mockUser.role = "trainer";
  showPage();
  expect(await screen.findByRole("button", { name: "View offers for Training opening" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "View offers for Board opening" })).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([list]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([true, false])("a lost offer response requires readback before another offer, persisted = %s", async persists => {
  showPage({ lost: true, persists });
  const panel = await chooseAndOffer();
  expect(await panel.findByRole("alert")).toHaveTextContent(/could not confirm/i);
  expect(detailReads()).toBe(1);
  expect(panel.queryByRole("button", { name: /offer place to|retry/i })).toBeNull();
  await refresh(panel);
  if (persists) await expectHeld(panel);
  else expect(await panel.findByRole("button", { name: "Offer place to Synthetic Zoe" })).toBeEnabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});
