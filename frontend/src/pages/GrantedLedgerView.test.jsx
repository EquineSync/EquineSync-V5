// FF-07-R009: a ledger share opens in the app, signed in, and shows what the server gives it.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "v1", role: "veterinarian" } }) }));
jest.mock("../components/BackLink", () => () => null);
import { api } from "../lib/api";
import GrantedLedgerView from "./GrantedLedgerView";

const mount = (path = "/horses/h1/ledger-view?grant_id=g1") => render(
  <MemoryRouter initialEntries={[path]}><Routes><Route path="/horses/:horseId/ledger-view" element={<GrantedLedgerView />} /></Routes></MemoryRouter>);

const VIEW = { horse_id: "h1", preview: false, identity: { name: "Bella" }, generated_at: "2026-11-07",
  material_records_notice: "Information material to a buyer cannot be hidden.", redactions_applied: ["owner_identity", "billing_identity"],
  care_profile: { handling_behavior: { notes: "bites when girthed", farrier_behavior: "calm" },
    stall_bedding: { stall_number: "12", banked_bedding_required: true, dust_sensitivity: false } },
  health: { medications: [{ id: "m1", name: "Bute", dosage: "1 g", frequency: "daily" }], vet_records: [], allergies: ["penicillin"] },
  farrier_history: [{ id: "f1", service_type: "Trim", date: "2026-10-01" }],
  daily_checks: Array.from({ length: 20 }, (_, i) => ({ id: `dc${i}`, check_type: "hoof_check", status: "ok", checked_at: "2026-11-01" })),
  alerts: [{ id: "a1", alert_type: "missed_medication", severity: "high", status: "open", last_seen_at: "2026-11-06" }],
  sections: { daily_checks: { shown: 20, truncated: true, cap: 20 }, alerts: { shown: 1, truncated: false, cap: 50 } } };

test("it reads the share signed in, through the app, and shows each section it was given", async () => {
  api.get.mockResolvedValue({ data: VIEW });
  mount();
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/ledger-view", { params: { grant_id: "g1" } });
  // The title line, then the details line: textContent joins them with no separator.
  expect(screen.getByTestId("ledger-view-medications")).toHaveTextContent("Bute1 g · Daily");
  expect(screen.getByTestId("ledger-view-farrier-history")).toHaveTextContent("Trim · 2026-10-01");
  // Every material section is shown, an empty one says so, as the no-hide rule says they're always part of a share.
  expect(screen.getByTestId("ledger-view-vet-records")).toHaveTextContent("None recorded.");
  expect(screen.getByTestId("ledger-view-care-profile")).toHaveTextContent("Handling behavior: Notes: bites when girthed · Farrier behavior: Calm");
  expect(screen.getByTestId("ledger-view-care-profile")).toHaveTextContent("Stall bedding: Stall number: 12 · Banked bedding required");
  expect(screen.getByTestId("ledger-view-care-profile")).not.toHaveTextContent("Dust sensitivity");
  expect(screen.getByTestId("ledger-view-allergies")).toHaveTextContent("Penicillin");
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Hidden in this share: Owner identity, Billing and insurance identity.");
  expect(screen.getByTestId("ledger-view-open-alerts")).toHaveTextContent("Missed medication · 2026-11-06High · Open");
  expect(screen.getByTestId("ledger-view-daily-checks")).toHaveTextContent("Hoof check");
  expect(screen.getByTestId("ledger-view-daily-checks-truncated")).toHaveTextContent("Showing 20 records. More are recorded than this share shows.");
  expect(screen.queryByTestId("ledger-view-open-alerts-truncated")).toBeNull();
  expect(screen.queryByTestId("ledger-view-preview")).toBeNull();
});

test("a preview says it's what the recipient sees", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, redactions_applied: [] } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toBeInTheDocument();
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Nothing is hidden in this share.");
});

test("a preview without the provider notes says the recipient also sees them", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, preview_notes_withheld: true, redactions_applied: [],
    sections: { ...VIEW.sections, provider_visit_notes: { shown: 0, truncated: false, cap: 100, owner_only: true } } } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toHaveTextContent(
    "This is what the person you shared it with sees. This share also includes the provider visit notes, which only the horse's owner (or a minor owner's guardian who can share for them) can preview.");
  // The share includes the notes, so the notice still says nothing is hidden, and the section says why it's empty here.
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Nothing is hidden in this share.");
});

test("a share that isn't the owner's says its provider notes aren't included, not that none are recorded", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, redactions_applied: [], provider_visit_notes: [],
    sections: { ...VIEW.sections, provider_visit_notes: { shown: 0, truncated: false, cap: 100, owner_only: true } } } });
  mount();
  expect(await screen.findByTestId("ledger-view-provider-visit-notes-owner-only")).toHaveTextContent(
    "Not included: only a share from the horse's owner (or a minor owner's guardian who can share for them) includes provider visit notes.");
  expect(screen.getByTestId("ledger-view-provider-visit-notes")).not.toHaveTextContent("None recorded.");
  expect(screen.getByTestId("ledger-view-notice")).toHaveTextContent("Nothing else is hidden in this share.");
});

test.each([
  ["revoked", "It also showed the provider visit notes", "The person this share is with saw this section."],
  ["expired", "It also showed the provider visit notes", "The person this share is with saw this section."],
  ["pending", "It is set to include the provider visit notes", "The person this share is with is set to see this section."],
  ["not_listed", "It is set to include the provider visit notes", "The person this share is with is set to see this section."],
  // held after a transfer of ownership until the new owner reviews it: nobody sees it now
  ["held_for_new_owner_review", "In effect, it would also include the provider visit notes",
    "The person this share is with would see this section if this share were in effect."],
])("a preview that withholds the notes speaks in the share's tense (%s)", async (state, banner, section) => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, preview_notes_withheld: true, share_state: state,
    provider_visit_notes: [],
    sections: { ...VIEW.sections, provider_visit_notes: { shown: 0, truncated: false, cap: 100, owner_only: true } } } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toHaveTextContent(banner);
  expect(screen.getByTestId("ledger-view-preview")).not.toHaveTextContent("This share also includes");
  expect(screen.getByTestId("ledger-view-provider-visit-notes-owner-only")).toHaveTextContent(section);
});

test("a preview that withholds the notes says so in the section", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, preview_notes_withheld: true, provider_visit_notes: [],
    sections: { ...VIEW.sections, provider_visit_notes: { shown: 0, truncated: false, cap: 100, owner_only: true } } } });
  mount();
  expect(await screen.findByTestId("ledger-view-provider-visit-notes-owner-only")).toHaveTextContent(
    "Not shown in your preview. The person this share is with sees this section.");
});

test("a preview with nothing withheld makes no claim about notes", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).not.toHaveTextContent("provider visit notes");
});

test.each([["revoked", "This share has ended"], ["expired", "This share has expired"], ["pending", "hasn't started yet"],
  ["not_listed", "paused until it is"], ["held_for_new_owner_review", "nobody sees it meanwhile"]])("a preview says why the recipient doesn't see it now (%s)", async (state, words) => {
  api.get.mockResolvedValue({ data: { ...VIEW, preview: true, share_state: state } });
  mount();
  expect(await screen.findByTestId("ledger-view-preview")).toHaveTextContent(words);
});

test("equipment and wellness rows say what they are", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, equipment: [{ id: "e1", category: "saddle", label: "Jumping saddle", brand: "CWD", size: "17" }],
    health: { ...VIEW.health, wellness: [{ id: "w1", created_at: "2026-11-01", appetite: 4, energy: 5 }] } } });
  mount();
  expect(await screen.findByTestId("ledger-view-equipment")).toHaveTextContent("Jumping saddleCWD · 17");
  expect(screen.getByTestId("ledger-view-wellness-checks")).toHaveTextContent("Appetite 4 · Energy 5");
});

test("a share that ended or isn't theirs shows the safe unavailable state, with no records", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  mount();
  expect(await screen.findByTestId("ledger-view-unavailable")).toBeInTheDocument();
  expect(screen.queryByText("Bella")).toBeNull();
});

test("a read that fails for another reason says so and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: VIEW });
  mount();
  expect(await screen.findByTestId("ledger-view-failed")).toHaveTextContent("couldn't be loaded");
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByRole("heading", { name: "Bella" })).toBeInTheDocument();
});

// Founder 14a (Providers Phase 1b): with visit_attribution on the server sends "provider_visits", and each visit and
// note names who made it and their practice; without it there is no such section, and the page shows none.
test("a share shows provider visits only when sent, each naming who made it and their practice", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW,
    provider_visits: [{ id: "e1", completed_at: "2026-11-01", category: "vet", follow_up_due: "2026-12-01",
                        attribution: { name: "Dr Rowe", practice: null } }],
    provider_visit_notes: [{ id: "n1", title: "Lameness check", created_at: "2026-11-02",
                             attribution: { name: null, practice: "Hill Vets" } }] } });
  mount();
  const visits = await screen.findByTestId("ledger-view-provider-visits");
  expect(visits).toHaveTextContent("Vet");
  expect(visits).toHaveTextContent("follow up by 2026-12-01");
  expect(visits).toHaveTextContent("Dr Rowe · Practice not recorded");
  expect(screen.getByTestId("ledger-view-provider-visit-notes")).toHaveTextContent("Provider not recorded · Hill Vets");
});

test("without the switch there is no provider visits section", async () => {
  api.get.mockResolvedValue({ data: VIEW });
  mount();
  await screen.findByTestId("ledger-view-provider-visit-notes");
  expect(screen.queryByTestId("ledger-view-provider-visits")).toBeNull();
});

test("FF-06-R008-A: a corrected entry in a share shows its label and each earlier version's values, never a reason or who", async () => {
  api.get.mockResolvedValue({ data: { ...VIEW, health: { ...VIEW.health, vet_records: [{ id: "v1", title: "Lameness re-check", date: "2026-11-03",
    correction_state: "corrected", corrections: [{ kind: "corrected", at: "2026-11-03", before: { title: "Lameness exam" }, after: { title: "Lameness re-check" } }] }] } } });
  mount();
  expect(await screen.findByTestId("correction-label-v1")).toHaveTextContent("Corrected");
  fireEvent.click(screen.getByTestId("correction-history-toggle-v1"));
  expect(screen.getByTestId("correction-entry-v1-0")).toHaveTextContent("Title: Lameness exam → Lameness re-check");
  expect(screen.getByTestId("correction-entry-v1-0")).not.toHaveTextContent("Reason");
});
