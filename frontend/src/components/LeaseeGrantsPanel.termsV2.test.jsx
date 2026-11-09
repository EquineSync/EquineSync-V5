// FF-07-R002 slice B2: the lease's own rights and requirements in the panel (founder, 3 Nov 2026).
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn() }));
let mockUser = { id: "owner-1", role: "horse_owner" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           guardLeave: (action) => action() };
});

import { toast } from "sonner";
import { api } from "../lib/api";
import LeaseeGrantsPanel, { MyLeaseeAccessCard } from "./LeaseeGrantsPanel";

const TERMS = {
  rights: { riding: { mode: "per_week", rides_per_week: 2, independent: true }, lessons: true, compete_and_haul: false,
            visit_at_will: false, other_riders: { owner: true, barn_trainer: true, lesson_students: false, named_user_ids: [] },
            no_sublease: true },
  requirements: { costs: { full_care: false, categories: ["board", "care"] }, lease_fee: { amount_cents: 45000, interval: "month" },
                  training_minimum: { level: "half", trainer_confirms: true }, ride_notice_hours: 24, rider_restrictions: [],
                  exercise_minimum_per_week: null, incident_reporting_hours: null, off_property: null, deposit: null,
                  equipment: null, ending: null, own_professionals: { trainer: false, vet: false, farrier: false }, custom: [] },
  note: null, recorded_at: "2026-11-03", recorded_by_user_id: "trainer-1",
};
const awaiting = { id: "hag_1", status: "pending", awaiting_agreement: true, granted_by_role: "trainer",
                   granted_by_user_id: "trainer-1", grantee: { full_name: "Lee", role: "horse_owner" },
                   created_at: "2026-11-03", history: [], lease_terms_v2: null, lease_terms_v2_version: 0 };
const context = { disclosure_wording: "When the lessee enters this horse in a show, the show organizer receives the owner's name.",
                  standing_notices: ["Care decisions and any issue with the horse are always relayed to the owner."] };

function listing(items, viewerRole) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/me/leasee-grants"
    ? { items }
    : { items, viewer_role: viewerRole, viewer_acts_as_owner: viewerRole === "owner", ...context } }));
}

beforeEach(() => { api.get.mockReset(); api.put.mockReset().mockResolvedValue({ data: {} }); api.post.mockReset().mockResolvedValue({ data: {} }); toast.success.mockReset(); });

test("the owner sets rights and requirements, agrees to the show disclosure, and saving approves them", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([awaiting], "owner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-v2-open-hag_1"));
  expect(screen.getByTestId("terms-standing-notices")).toHaveTextContent("always relayed to the owner");
  await userEvent.selectOptions(screen.getByTestId("terms-riding-mode"), "per_week");
  await userEvent.clear(screen.getByTestId("terms-rides-per-week"));
  await userEvent.type(screen.getByTestId("terms-rides-per-week"), "2");
  await userEvent.click(screen.getByTestId("terms-lessons"));
  await userEvent.click(screen.getByTestId("terms-compete"));
  await userEvent.click(screen.getByTestId("terms-cost-board"));
  await userEvent.type(screen.getByTestId("terms-lease-fee"), "450");
  await userEvent.selectOptions(screen.getByTestId("terms-training-level"), "half");
  await userEvent.click(screen.getByTestId("terms-disclosure-agree"));
  await userEvent.click(screen.getByTestId("terms-v2-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  const [url, body] = api.put.mock.calls[0];
  expect(url).toBe("/horses/h1/leasee-grants/hag_1/lease-terms");
  expect(body.expected_version).toBe(0);
  expect(body.agree_show_disclosure).toBe(true);
  expect(body.terms.rights.riding).toEqual({ mode: "per_week", rides_per_week: 2, independent: true });
  expect(body.terms.rights.lessons && body.terms.rights.compete_and_haul).toBe(true);
  expect(body.terms.requirements.costs.categories).toEqual(["board"]);
  expect(body.terms.requirements.lease_fee).toEqual({ amount_cents: 45000, interval: "month" });
  expect(body.terms.requirements.training_minimum).toEqual({ level: "half", trainer_confirms: false });
  expect(toast.success).toHaveBeenCalledWith("Lease terms saved and approved.");
});

test("a trainer's draft never carries the owner's disclosure agreement and waits for the owner's approval", async () => {
  mockUser = { id: "trainer-1", role: "trainer" };
  listing([awaiting], "trainer");
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-v2-open-hag_1"));
  await userEvent.click(screen.getByTestId("terms-compete"));
  expect(screen.queryByTestId("terms-disclosure")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("terms-v2-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(api.put.mock.calls[0][1]).not.toHaveProperty("agree_show_disclosure");
  expect(toast.success).toHaveBeenCalledWith("Lease terms saved; the owner approves them next.");
});

test("the owner sees a drafted lease's terms and approves that version", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([{ ...awaiting, lease_terms_v2: TERMS, lease_terms_v2_version: 3, lease_terms_v2_owner_approved: false }], "owner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  const summary = await screen.findByTestId("lease-terms-v2-summary");
  expect(summary).toHaveTextContent("2 rides in any 7 days, independently");
  expect(summary).toHaveTextContent("Pays: Board, Care (vet, farrier, etc.)");
  expect(summary).toHaveTextContent("Lease fee $450.00 a month");
  expect(summary).toHaveTextContent("At least Half training (trainer confirms sessions to the owner)");
  expect(screen.getByTestId("leasee-grant-terms-v2-approval-hag_1")).toHaveTextContent("Waiting for the owner's approval.");
  await userEvent.click(screen.getByTestId("leasee-grant-terms-v2-approve-hag_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/lease-terms/approve", { expected_version: 3 }));
});

test("the lessee's card shows the terms they accept by signing", async () => {
  listing([{ ...awaiting, lease_terms_v2: TERMS, horse: { name: "Bella" } }]);
  render(<MyLeaseeAccessCard />);
  expect(await screen.findByTestId("lease-terms-v2-summary")).toHaveTextContent("24 hours' notice before riding");
  expect(screen.getByTestId("my-leasee-awaiting-hag_1")).toHaveTextContent("Starts when the lease agreement is signed.");
});


test("a stale editor sends the version it opened at, and the owner can agree to the disclosure while approving", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  const draft = { ...awaiting, lease_terms_v2: { ...TERMS, rights: { ...TERMS.rights, compete_and_haul: true } },
                  lease_terms_v2_version: 2, lease_terms_v2_owner_approved: false };
  listing([draft], "owner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-v2-open-hag_1"));     // opened at version 2
  listing([{ ...draft, lease_terms_v2_version: 5 }], "owner");                               // someone saves meanwhile
  await userEvent.click((await screen.findByTestId("leasee-grant-terms-v2-approve-disclosure-hag_1")).querySelector("input"));
  await userEvent.click(screen.getByTestId("leasee-grant-terms-v2-approve-hag_1"));          // reloads: the row is now v5
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/lease-terms/approve",
    { expected_version: 2, agree_show_disclosure: true }));
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(1));
  await userEvent.click(screen.getByTestId("terms-v2-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(api.put.mock.calls[0][1].expected_version).toBe(2);
});

test("approving never withdraws a disclosure agreement the owner gave earlier", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([{ ...awaiting, lease_terms_v2: { ...TERMS, rights: { ...TERMS.rights, compete_and_haul: true } },
             lease_terms_v2_version: 4, lease_terms_v2_owner_approved: false,
             show_disclosure: { agreed_at: "2026-11-03", version: "lease-show-organizer-v1" } }], "owner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  const box = (await screen.findByTestId("leasee-grant-terms-v2-approve-disclosure-hag_1")).querySelector("input");
  expect(box).toBeChecked();
  await userEvent.click(screen.getByTestId("leasee-grant-terms-v2-approve-hag_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/leasee-grants/hag_1/lease-terms/approve",
    { expected_version: 4 }));
});

test("a reader who only reads as owner is not offered approval", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager" };
  api.get.mockImplementation(() => Promise.resolve({ data: { items: [{ ...awaiting, lease_terms_v2: TERMS, lease_terms_v2_version: 1,
    lease_terms_v2_owner_approved: false }], viewer_role: "owner", viewer_acts_as_owner: false, ...context } }));
  render(<LeaseeGrantsPanel horseId="h1" />);
  await screen.findByTestId("leasee-grant-terms-v2-approval-hag_1");
  expect(screen.queryByTestId("leasee-grant-terms-v2-approve-hag_1")).not.toBeInTheDocument();
});

test("the lessee's card marks an unapproved draft", async () => {
  listing([{ ...awaiting, lease_terms_v2: TERMS, lease_terms_v2_owner_approved: false, horse: { name: "Bella" } }]);
  render(<MyLeaseeAccessCard />);
  expect(await screen.findByTestId("my-leasee-terms-draft-hag_1")).toHaveTextContent("waiting for the owner's approval");
});

// Founder C70 (8 Nov 2026): a lease may grant its lessee care requests, offered only while the server says so.
test("with care requests offered, the owner can grant them", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  api.get.mockImplementation((url) => Promise.resolve({ data: { items: [awaiting], viewer_role: "owner",
    viewer_acts_as_owner: true, ...context, lease_terms_v2_options: { care_requests: true } } }));
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-v2-open-hag_1"));
  await userEvent.click(screen.getByTestId("terms-care-requests"));
  await userEvent.click(screen.getByTestId("terms-v2-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(api.put.mock.calls[0][1].terms.rights.care_requests).toBe(true);
});

test("without the offer there is no care requests box and nothing about it is sent, even from saved terms", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([{ ...awaiting, lease_terms_v2: { ...TERMS, rights: { ...TERMS.rights, care_requests: true } },
             lease_terms_v2_version: 1 }], "owner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-v2-open-hag_1"));
  expect(screen.queryByTestId("terms-care-requests")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("terms-v2-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(api.put.mock.calls[0][1].terms.rights).not.toHaveProperty("care_requests");
});

test("a lease that grants care requests says so in its summary", async () => {
  listing([{ ...awaiting, lease_terms_v2: { ...TERMS, rights: { ...TERMS.rights, care_requests: true } }, horse: { name: "Bella" } }]);
  render(<MyLeaseeAccessCard />);
  expect(await screen.findByTestId("lease-terms-v2-summary")).toHaveTextContent(
    "send care requests to the barn (the owner is told of each)");
});
