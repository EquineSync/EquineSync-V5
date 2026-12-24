// FF-46-R004: under each step an accepted place waits on, a link to the page where staff do it, shown only to someone
// that page's route admits, and one sentence saying the list doesn't change when a step is done there (nothing on the
// server clears a step: core/service_openings.py). The same table drives both halves: the links each role sees on the
// panel, and the real App's route guards at each link's address, so a link never opens a refusal.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import App from "../App";
import ServiceOpenings from "./ServiceOpenings";

jest.mock("../context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
jest.mock("../components/NotificationsBell", () => () => null);
jest.mock("../components/ProfileMenu", () => () => null);
jest.mock("../components/LaunchMoment", () => () => null);

const ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];   // whoever /operations/service-openings admits
const SENTENCE = "Each step is done on its own page. This list doesn't change when a step is done there.";
// [step, does the place name a rider, the link's words, its address, the roles that see it]
const LINKS = [
  ["agreement", false, "Forms and Signatures", "/forms-signatures", ROLES],
  ["guardian", true, "Rider Profile", "/rider-profiles/rider1", ROLES],
  ["guardian", false, "Riders", "/riders", ["admin", "barn_owner"]],
  ["payer", false, "Billing Responsibilities", "/billing/responsibilities", ["admin", "barn_owner", "barn_manager"]],
];
const CASES = LINKS.flatMap(([step, named, words, to, roles]) => ROLES.map(role => [step, named, words, to, role, roles.includes(role)]));

// A training opening, which every role here sees (a trainer sees only training and lesson openings: ServiceOpenings.jsx).
const opening = { id: "training1", label: "Training opening", service: "training", barn_id: "barn1", status: "open", capacity: 1, places_free: 0, places_held: 1 };
const signIn = (role) => useAuth.mockReturnValue({ loading: false, user: { id: "staff1", role, barn_id: opening.barn_id, full_name: "Synthetic staff" } });
const accepted = (steps, riderId) => ({ id: "z1", opening_id: opening.id, state: "accepted_pending_steps", contact_name: "Synthetic Zoe",
  ...(riderId ? { rider_id: riderId } : {}), acceptance: { pending_steps: steps } });

async function pendingSteps(steps, riderId) {
  api.get.mockImplementation(async (url) => {
    if (url === "/service-openings") return { data: { items: [opening] } };
    if (url === "/service-openings/" + opening.id) return { data: { ...opening, queue: [], others: [accepted(steps, riderId)] } };
    throw new Error("Unexpected read " + url);
  });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View offers for " + opening.label }));
  const panel = within(screen.getByRole("region", { name: "Offers for " + opening.label }));
  return within(await panel.findByRole("list", { name: "Pending steps" }));
}

beforeEach(() => { sessionStorage.clear(); api.get.mockReset(); api.post.mockReset(); });

describe("the links under each pending step", () => {
  test.each(CASES)("%s (rider named: %s): %s to %s for %s, shown %s", async (step, named, words, to, role, shown) => {
    signIn(role);
    const list = await pendingSteps([step], named ? "rider1" : null);
    const link = list.queryByRole("link", { name: words });
    if (shown) expect(link).toHaveAttribute("href", to);
    else expect(link).not.toBeInTheDocument();
    expect(list.getAllByRole("listitem")[0].firstChild).toHaveTextContent(/^(Agreement to sign|Guardian or adult age to confirm|Payer to set up)$/);
  });

  test("the list says it doesn't change when a step is done on its own page", async () => {
    signIn("barn_manager");
    await pendingSteps(["agreement", "guardian", "payer"], null);
    expect(screen.getByText(SENTENCE)).toBeInTheDocument();
  });

  test("a step this screen doesn't know is named in words and has no link", async () => {
    signIn("admin");
    const list = await pendingSteps(["insurance"], null);
    expect(list.getByRole("listitem")).toHaveTextContent(/^Another step$/);
    expect(list.queryByRole("link")).not.toBeInTheDocument();
  });
});

describe("each link's page admits exactly whoever sees the link", () => {
  test.each(CASES)("%s (rider named: %s): %s at %s for %s, admitted %s", async (_step, _named, _words, to, role, shown) => {
    signIn(role);
    api.get.mockImplementation(() => Promise.reject(new Error("offline")));
    window.history.pushState({}, "", to);
    render(<App />);
    if (!shown) {
      expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
    } else {
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
      expect(screen.queryByTestId("forbidden-page")).not.toBeInTheDocument();
    }
  });
});
