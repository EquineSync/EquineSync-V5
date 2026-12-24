// FF-46-R004 follow-up: each pending step says where it stands, as the server read it from that step's own workflow
// (core/service_openings.step_states). An agreement with no type of its own says to confirm it on Forms & Signatures.
// A states list that doesn't name exactly the stored steps, in their order, shows the steps without states, as from a
// server that has none, and keeps the sentence that the list doesn't change.
import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

jest.mock("../context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));

const SENTENCE = "Each step is done on its own page. This list doesn't change when a step is done there.";
const STEPS = ["agreement", "guardian", "payer"];

async function pendingSteps(service, stepStates, steps = STEPS) {
  const opening = { id: service + "1", label: service + " opening", service, barn_id: "barn1", status: "open", capacity: 1,
    places_free: 0, places_held: 1 };
  useAuth.mockReturnValue({ loading: false, user: { id: "staff1", role: "barn_owner", barn_id: "barn1", full_name: "Synthetic staff" } });
  const accepted = { id: "z1", opening_id: opening.id, state: "accepted_pending_steps", contact_name: "Synthetic Zoe",
    acceptance: { pending_steps: steps }, ...(stepStates === undefined ? {} : { step_states: stepStates }) };
  api.get.mockImplementation(async (url) => {
    if (url === "/service-openings") return { data: { items: [opening] } };
    if (url === "/service-openings/" + opening.id) return { data: { ...opening, queue: [], others: [accepted] } };
    throw new Error("Unexpected read " + url);
  });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
  const panel = within(screen.getByRole("region", { name: "Offers for " + opening.label }));
  return within(await panel.findByRole("list", { name: "Pending steps" }));
}
const states = (...pairs) => pairs.map(([step, state]) => ({ step, state }));

beforeEach(() => { sessionStorage.clear(); api.get.mockReset(); api.post.mockReset(); });

test("each step says where it stands, in words, and the sentence about an unchanging list goes", async () => {
  const list = await pendingSteps("board", states(["agreement", "done"], ["guardian", "waiting"], ["payer", "payer_to_accept"]));
  const [agreement, guardian, payer] = list.getAllByRole("listitem");
  expect(agreement).toHaveTextContent(/^Agreement to sign Done · Forms & Signatures$/);
  expect(guardian).toHaveTextContent(/^Guardian or adult age to confirm Waiting · Riders$/);
  expect(payer).toHaveTextContent(/^Payer to set up Waiting for the payer to accept · Who Pays$/);
  expect(within(agreement).getByText("Done").closest("[data-tone]")).toHaveAttribute("data-tone", "success");
  expect(within(payer).getByText("Waiting for the payer to accept").closest("[data-tone]")).toHaveAttribute("data-tone", "neutral");
  expect(screen.queryByText(SENTENCE)).not.toBeInTheDocument();
});

test("an agreement with no type of its own has no state: it says to confirm it on Forms & Signatures", async () => {
  const list = await pendingSteps("training", states(["agreement", "confirm"], ["guardian", "done"], ["payer", "waiting"]));
  const agreement = list.getAllByRole("listitem")[0];
  expect(agreement).toHaveTextContent(/^Agreement to sign · Confirm on Forms & Signatures\.$/);
  expect(within(agreement).getByRole("link", { name: "Forms & Signatures" })).toHaveAttribute("href", "/forms-signatures");
  expect(within(agreement).queryByText(/^(Done|Waiting)$/)).not.toBeInTheDocument();
});

test.each([
  ["no states, as from an older server", undefined],
  ["states that aren't a list", { agreement: "done" }],
  ["one state short", states(["agreement", "done"], ["guardian", "done"])],
  // The steps' own states first, then one for a step that isn't stored: only the length check refuses it.
  ["one state too many", states(["agreement", "done"], ["guardian", "done"], ["payer", "done"], ["insurance", "done"])],
  ["the steps in another order", states(["guardian", "done"], ["agreement", "done"], ["payer", "done"])],
  ["a state not known here", states(["agreement", "signed"], ["guardian", "done"], ["payer", "done"])],
  ["confirm on a step other than the agreement", states(["agreement", "done"], ["guardian", "done"], ["payer", "confirm"])],
])("%s: the steps show without states and the sentence stays", async (_name, stepStates) => {
  const list = await pendingSteps("board", stepStates);
  expect(list.getAllByRole("listitem").map(item => item.textContent)).toEqual(
    ["Agreement to sign · Forms & Signatures", "Guardian or adult age to confirm · Riders", "Payer to set up · Who Pays"]);
  expect(screen.getByText(SENTENCE)).toBeInTheDocument();
});

test("a step named twice is not read as two states", async () => {
  const list = await pendingSteps("board", states(["agreement", "done"], ["agreement", "done"]), ["agreement", "agreement"]);
  expect(list.queryAllByText("Done")).toHaveLength(0);
  expect(screen.getByText(SENTENCE)).toBeInTheDocument();
});
