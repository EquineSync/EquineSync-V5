// FF-06-R004 (staging walk 18 Dec): the owner declined a requested colour change and the toast said "Declined", but the
// Passport section kept "Color Unknown · Disputed · A change to this is waiting for the owner." until the page was opened
// again. HorsePassportView reads once when it mounts; the owner page now re-reads it after the owner decides a request,
// and on Refresh care, as the staff identity panel already does after a save (HorseIdentityPanel.jsx).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
const mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/TrustWorkflowPanel", () => () => null);
jest.mock("../components/OwnerWellbeingPanel", () => () => null);
jest.mock("../components/CompactBillingCard", () => () => null);
// The owner's accept or decline, as HorseIdentityEdit reports it after the server answers (HorseIdentityEdit.jsx act()).
jest.mock("../components/HorseIdentityEdit", () => ({ onChanged }) => <button type="button" onClick={() => onChanged?.()}>Owner decides</button>);
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

const ledger = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [], visible_sections: { identity: { name: "Juniper" } },
  recent_owner_requests: [], training_summary: {} };
const waiting = { state: "unknown", value: null, disputed: true, disputed_reason: "A change to this is waiting for the owner." };
const passport = (notice, color) => ({ generated_at: "2026-12-18T05:57:00Z", notice, fields: { color } });
let answers;
let scrolledTo;
const passportReads = () => api.get.mock.calls.filter(([url]) => url === "/horses/Juniper/passport").length;

beforeEach(() => {
  jest.clearAllMocks();
  answers = [passport("first read", waiting), passport("second read", { state: "unknown", value: null, disputed: false }),
    passport("third read", { state: "unknown", value: null, disputed: false })];
  api.get.mockImplementation((url) => (url === "/horses/Juniper/passport"
    ? Promise.resolve(answers[Math.min(passportReads() - 1, answers.length - 1)]).then((data) => ({ data })) : Promise.resolve({ data: ledger })));
  scrolledTo = [];
  Element.prototype.scrollIntoView = function scroll() { scrolledTo.push(this.id); };
});
const show = (entry = "/owner/horses/Juniper") => render(<MemoryRouter initialEntries={[entry]}><Routes>
  <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);

test("the owner's decision re-reads the passport, so the declined change no longer shows as waiting", async () => {
  show();
  expect(await screen.findByTestId("horse-passport-dispute-color")).toHaveTextContent("A change to this is waiting for the owner.");
  expect(passportReads()).toBe(1);
  fireEvent.click(screen.getByText("Owner decides"));
  expect(await screen.findByText("second read")).toBeInTheDocument();
  expect(screen.getByTestId("horse-passport-field-color")).not.toHaveTextContent("Disputed");
  expect(screen.queryByTestId("horse-passport-dispute-color")).not.toBeInTheDocument();
  expect(passportReads()).toBe(2);
});

test("Refresh care re-reads the passport too", async () => {
  show();
  expect(await screen.findByText("first read")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh care" }));
  expect(await screen.findByText("second read")).toBeInTheDocument();
  expect(passportReads()).toBe(2);
});

// Read in place: with the address at #passport (the page's Passport link), the re-read keeps the section on screen,
// so the page does not jump back down to it while the owner reads the toast and receipt where they decided.
test("at #passport, a decision re-reads in place: the section stays, and the page does not land on it again", async () => {
  let second;
  answers[1] = new Promise((resolve) => { second = resolve; });
  show("/owner/horses/Juniper#passport");
  expect(await screen.findByTestId("horse-passport-dispute-color")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("passport"));
  scrolledTo = [];
  fireEvent.click(screen.getByText("Owner decides"));
  await waitFor(() => expect(passportReads()).toBe(2));
  expect(screen.getByText("first read")).toBeInTheDocument();
  expect(screen.getByTestId("owner-passport-link")).toBeInTheDocument();
  await act(async () => { second(passport("second read", { state: "unknown", value: null, disputed: false })); });
  expect(screen.getByText("second read")).toBeInTheDocument();
  expect(scrolledTo).not.toContain("passport");
});
