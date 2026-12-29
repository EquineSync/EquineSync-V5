// G1 WS-E: contacts to call, escalation with managers notified, append-only evidence, seal.
import React from "react";
const mockCareExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => ({
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../lib/vetDisclaimer", () => ({ readDisclaimer: () => Promise.resolve({ due: null, version: "v", paragraphs: [], text_sha256: null }), agreeToDisclaimer: jest.fn(), textChanged: () => false }));   // #1588: agreed (VetDisclaimerGate.test.jsx covers the gate)
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import IncidentDetail from "./IncidentDetail";

const detail = (over = {}) => ({
  id: "i1", title: "Comet loose in the lane", status: "open", horse_name: "Comet", escalations: [], evidence: [],
  escalation_levels: ["manager", "owner", "vet", "emergency_services"],
  emergency_contacts: [{ id: "c1", scope: "horse", person_name: "Olive Owner", relationship: "owner", phone: "555-0100", priority: 1 }, { id: "c2", scope: "barn", person_name: "Dr Vet", relationship: "vet", phone: "555-0200", priority: 1 }],
  ...over,
});

test("a groom sees who to call, escalates, and adds a statement, but cannot resolve or preserve", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValue({ data: detail() });
  api.post.mockResolvedValue({ data: {} });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0100");
  expect(screen.getByTestId("incident-contact-c1")).toHaveTextContent("Comet's contact");
  expect(screen.queryByTestId("incident-resolve-submit")).not.toBeInTheDocument();
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("incident-escalate-level"), "vet");
  await userEvent.type(screen.getByTestId("incident-escalate-note"), "Cut on the near fore, bleeding");
  await userEvent.click(screen.getByTestId("incident-escalate-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("escalate", { level: "vet", note: "Cut on the near fore, bleeding" }));
  await userEvent.type(screen.getByTestId("incident-evidence-text"), "Saw him jump the gate at 6:10");
  await userEvent.click(screen.getByTestId("incident-evidence-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("evidence", { kind: "statement", text: "Saw him jump the gate at 6:10" }));
});

test("a manager resolves and preserves; a sealed incident shows the seal and marks later evidence", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValue({ data: detail({ preserved_at: "2026-09-23", preserved_by_name: "Ada", preserved_evidence_count: 1, preserved_evidence_ids: ["e1"], preserved_chain_sha256: "abcdef0123456789",
    evidence: [{ id: "e1", kind: "statement", text: "First", recorded_by_name: "Gus", recorded_at: "2026-09-23", sha256: "1111111111aa" }, { id: "e2", kind: "link", url: "https://x/y.jpg", recorded_by_name: "Gus", recorded_at: "2026-09-23", sha256: "2222222222bb" }] }) });
  api.post.mockResolvedValue({ data: {} });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-preserved")).toHaveTextContent("seal abcdef012345");
  expect(screen.getByTestId("incident-evidence-e2")).toHaveTextContent("after the seal");
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
  await userEvent.type(screen.getByTestId("incident-resolve-text"), "Caught, vet stitched the cut");
  await userEvent.click(screen.getByTestId("incident-resolve-submit"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("resolve", { resolution: "Caught, vet stitched the cut" }));
});

test("a barn owner reads the incident (who to call, escalations, evidence) but is offered no action the server refuses", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  api.get.mockResolvedValue({ data: detail({
    escalations: [{ id: "s1", level: "manager", by_name: "Gina Groom", at: "2026-10-31T10:00:00Z" }],
    evidence: [{ id: "e1", kind: "statement", text: "Seen at the gate", recorded_by_name: "Gina Groom", recorded_at: "2026-10-31T10:05:00Z" }],
  }) });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0100");
  expect(screen.getByTestId("incident-evidence-e1")).toBeInTheDocument();
  expect(screen.getByText("To manager")).toBeInTheDocument();
  for (const id of ["incident-escalate-submit", "incident-escalate-level", "incident-evidence-submit", "incident-evidence-text",
    "incident-resolve-submit", "incident-preserve"]) {
    expect(screen.queryByTestId(id)).not.toBeInTheDocument();
  }
});

test("a delegated incident:resolve counts, but only alongside incident:evidence, which every editor action needs", async () => {
  api.get.mockResolvedValue({ data: detail() });
  useAuth.mockReturnValue({ user: { role: "groom", delegated_capabilities: ["incident:resolve"] } });
  const { unmount } = render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-resolve-submit")).toBeInTheDocument();
  expect(screen.getByTestId("incident-preserve")).toBeInTheDocument();
  unmount();
  useAuth.mockReturnValue({ user: { role: "barn_owner", delegated_capabilities: ["incident:resolve"] } });
  render(<IncidentDetail incidentId="i1" />);
  await screen.findByTestId("incident-call-c1");
  expect(screen.queryByTestId("incident-resolve-submit")).not.toBeInTheDocument();
  expect(screen.queryByTestId("incident-preserve")).not.toBeInTheDocument();
});

describe("FF-41-R002: the care an incident stopped", () => {
  const tasks = [
    { id: "t1", title: "Bute", category: "medication", status: "scheduled", scheduled_at: "2026-11-07T08:00:00Z" },
    { id: "t2", title: "Morning feed", category: "feed", status: "completed", scheduled_at: "2026-11-07T07:00:00Z" },
    { id: "t3", title: "Turn out", category: "turnout_out", status: "scheduled", scheduled_at: "2026-11-07T09:00:00Z" },
  ];
  const getFor = (incident) => (url) => Promise.resolve({ data: url === "/tasks" ? { items: tasks } : url.startsWith("/incidents/") ? incident : {} });

  test("staff pick an open task and record it as not done, with the reason and what was done instead", async () => {
    useAuth.mockReturnValue({ user: { role: "groom" } });
    api.get.mockImplementation(getFor(detail({ horse_id: "h1" })));
    render(<IncidentDetail incidentId="i1" />);
    const choose = await screen.findByTestId("incident-care-exception-task");
    // Only open care is offered; turnout stays on its own board.
    expect(Array.from(choose.querySelectorAll("option")).map((o) => o.value)).toEqual(["", "t1"]);
    expect(screen.getByTestId("incident-care-exception-submit")).toBeDisabled();
    await userEvent.selectOptions(choose, "t1");
    await userEvent.type(screen.getByTestId("incident-care-exception-reason"), "Vet said hold it");
    await userEvent.type(screen.getByTestId("incident-care-exception-substitute"), "Cold hosed");
    await userEvent.click(screen.getByTestId("incident-care-exception-submit"));
    await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("care_exception",
      { task_id: "t1", reason: "Vet said hold it", substitute_action: "Cold hosed" }));
    // Not done is the only thing this records: there is no button that marks the care done.
    expect(screen.queryByRole("button", { name: /^(mark |record )?(as )?(done|given|completed)$/i })).not.toBeInTheDocument();
  });

  test("recorded exceptions and the lesson's stop are shown, and a changed record says so", async () => {
    useAuth.mockReturnValue({ user: { role: "barn_manager" } });
    api.get.mockImplementation(getFor(detail({ horse_id: "h1",
      safety_stops: [{ id: "s1", subject_type: "rider", status: "active", reason: "Fell at the oxer" }],
      care_exceptions: [
        { id: "x1", category: "medication", reason: "Vet said hold it", substitute_action: "Cold hosed", stands: true, at: "2026-11-07" },
        { id: "x2", category: "feed", reason: "Off feed", stands: false, at: "2026-11-07" }] })));
    render(<IncidentDetail incidentId="i1" />);
    expect(await screen.findByTestId("incident-safety-stop-s1")).toHaveTextContent("Safety stop on the rider");
    expect(screen.getByTestId("incident-care-exception-x1")).toHaveTextContent("Done instead: Cold hosed");
    expect(screen.getByTestId("incident-care-exception-x1")).not.toHaveTextContent("record changed since");
    expect(screen.getByTestId("incident-care-exception-x2")).toHaveTextContent("record changed since");
  });

  test("the picker asks for the day around the incident and reads again after a record", async () => {
    useAuth.mockReturnValue({ user: { role: "barn_manager" } });
    api.get.mockImplementation(getFor(detail({ horse_id: "h1", occurred_at: "2026-11-07T10:00:00Z" })));
    render(<IncidentDetail incidentId="i1" />);
    await screen.findByTestId("incident-care-exception-task");
    const reads = () => api.get.mock.calls.filter(([url]) => url === "/tasks");
    expect(reads()[0][1].params).toEqual({ horse_id: "h1", start: "2026-11-06T10:00:00.000Z", end: "2026-11-08T10:00:00.000Z", limit: 200 });
    await userEvent.selectOptions(screen.getByTestId("incident-care-exception-task"), "t1");
    await userEvent.type(screen.getByTestId("incident-care-exception-reason"), "Vet said hold it");
    const before = reads().length;
    await userEvent.click(screen.getByTestId("incident-care-exception-submit"));
    await waitFor(() => expect(reads().length).toBeGreaterThan(before));
  });

  test("someone delegated evidence who isn't barn staff isn't offered the task board", async () => {
    useAuth.mockReturnValue({ user: { role: "vet", delegated_capabilities: ["incident:evidence"], capabilities: ["incident:evidence"] } });
    api.get.mockImplementation(getFor(detail({ horse_id: "h1" })));
    render(<IncidentDetail incidentId="i1" />);
    await screen.findByTestId("incident-care-stopped");
    expect(screen.queryByTestId("incident-care-exception-form")).not.toBeInTheDocument();
    expect(api.get.mock.calls.some(([url]) => url === "/tasks")).toBe(false);
  });

  test("a barn owner, a resolved incident and an incident with no horse offer no exception form", async () => {
    api.get.mockReset();
    for (const [role, incident] of [["barn_owner", detail({ horse_id: "h1" })], ["barn_manager", detail({ horse_id: "h1", status: "resolved" })],
      ["barn_manager", detail({})]]) {
      useAuth.mockReturnValue({ user: { role } });
      api.get.mockImplementation(getFor(incident));
      const { unmount } = render(<IncidentDetail incidentId="i1" />);
      await screen.findByTestId("incident-care-stopped");
      expect(screen.queryByTestId("incident-care-exception-form")).not.toBeInTheDocument();
      unmount();
    }
  });
});

// FF-41-R005: where the server has specialist reports, the incident shows them; its own tests are beside the panel.
test("the incident carries its specialist reports where the server has them", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/incidents/i1/specialist-reports" ? [] : detail() }));
  render(<IncidentDetail incidentId="i1" />);
  const panel = await screen.findByTestId("specialist-reports");
  expect(screen.getByTestId("incident-detail-i1")).toContainElement(panel);
  expect(panel).toHaveTextContent("No specialist report yet.");
});

test.each([
  ["a confirmed change of owner", { state: "lapsed", owner_change_confirmed: true }, true],
  ["a co-owner change or merge without confirmation", { state: "lapsed", owner_change_confirmed: false }, false],
  ["an older instruction ended by a later ownership stamp (worded as a change of owner without confirmation)", { state: "lapsed" }, false],
  ["the older API's stale response", { state: "set_before_owner_change" }, false],
])("the incident explains %s without showing the previous instructions", async (_case, lapse, confirmed) => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockImplementation(async url => ({ data: url.endsWith("/emergency-authorization")
    ? { set: true, authorized: true, max_amount: 300, preferred_vet: "Seller vet", owner_changed_at: "2026-11-05", ...lapse }
    : detail({ horse_id: "horse-1" }) }));
  render(<IncidentDetail incidentId="i1" />);
  const line = await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  expect(line.textContent.startsWith("Authorization Record: ")).toBe(true);   // #1588: the record's name
  expect(line).toHaveTextContent(/reach the current owner before treatment/i);
  if (confirmed) {
    expect(line).toHaveTextContent(/new owner/i);
  } else {
    expect(line).toHaveTextContent(/owner needs to set a fresh authorization/i);
    expect(line).not.toHaveTextContent(/new owner|ownership changed|2026-11-05/i);
  }
  expect(line).not.toHaveTextContent(/300|Seller vet/);
});

// #1588: staff on an incident read the owner's approved vets and the vets never to call, whenever stored.
test("the incident names the owner's approved vets and the vets never to call", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockImplementation(async url => ({ data: url.endsWith("/emergency-authorization")
    ? { set: true, authorized: true, max_amount: 300, approved_vets: [{ name: "Dr Ada Hart", practice: "Hart Equine", phone: "555-0100" },
      { name: "Dr Cy Lane", phone: "555-0300" }], excluded_vets: [{ name: "Dr Bo Kerr", practice: null, phone: null }] }
    : detail({ horse_id: "horse-1" }) }));
  render(<IncidentDetail incidentId="i1" />);
  const approved = await screen.findByTestId("incident-approved-vets", {}, { timeout: 5000 });
  expect(approved).toHaveTextContent("Approved Vets: Dr Ada Hart · Hart Equine · 555-0100; Dr Cy Lane · 555-0300");
  expect(screen.getByTestId("incident-excluded-vets")).toHaveTextContent("Excluded Vets, Never Call: Dr Bo Kerr");
});

test.each([
  ["a record with no list stored", { set: true, authorized: true, max_amount: 300 }],
  ["a record with empty lists", { set: true, authorized: true, max_amount: 300, approved_vets: [], excluded_vets: [] }],
  ["a lapsed record", { set: false, state: "lapsed", approved_vets: [{ name: "Seller vet", phone: "555-0999" }], excluded_vets: [{ name: "Dr Bo Kerr" }] }],
])("%s names no vets", async (_case, read) => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockImplementation(async url => ({ data: url.endsWith("/emergency-authorization") ? read : detail({ horse_id: "horse-1" }) }));
  render(<IncidentDetail incidentId="i1" />);
  await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  expect(screen.queryByTestId("incident-approved-vets")).toBeNull();
  expect(screen.queryByTestId("incident-excluded-vets")).toBeNull();
  expect(screen.queryByText(/Seller vet|Dr Bo Kerr/)).toBeNull();
});

// Owner notices PR 1 (FF-41-R003, #1700 8019504214): the owner side reads the resolution, so its box says so.
test.each([["h1", true], [null, false]])("the resolution box says the horse's owner can read it (horse %s)",
  async (horseId, says) => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValue({ data: detail({ horse_id: horseId }) });
  render(<IncidentDetail incidentId="i1" />);
  await screen.findByTestId("incident-resolve-text");
  expect(screen.queryByText("This horse's owner can read this.") !== null).toBe(says);
  });

// Owner notices PR 2 (FF-41-R003, #1700 7904421907): staff see who was told and when, as "told", never "read".
test("staff see which owners were told, and when", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValue({ data: detail({ horse_id: "h1", owners_told: [
    { user_id: "u1", name: "Olive Owner", why: "reported", told_at: "2026-12-24T06:00:00Z" },
    { user_id: "u2", name: "Gina Guardian", why: "escalated", told_at: "2026-12-24T07:00:00Z" }] }) });
  render(<IncidentDetail incidentId="i1" />);
  await waitFor(() => expect(screen.queryByTestId("incident-owners-told")).toBeInTheDocument());
  const told = screen.getByTestId("incident-owners-told");
  expect(told).toHaveTextContent("Olive Owner, told 2026-12-24T06:00:00Z when it was reported");
  expect(told).toHaveTextContent("Gina Guardian, told 2026-12-24T07:00:00Z when it was escalated to the owner");
  expect(told).not.toHaveTextContent(/read/i);
});

test("an incident no owner was told about says so, and one without the list shows none", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValue({ data: detail({ horse_id: "h1", owners_told: [] }) });
  const { unmount } = render(<IncidentDetail incidentId="i1" />);
  await waitFor(() => expect(screen.queryByTestId("incident-owners-told")).toBeInTheDocument());
  expect(screen.getByTestId("incident-owners-told")).toHaveTextContent("No owner has been told.");
  unmount();
  api.get.mockResolvedValue({ data: detail({ horse_id: "h1" }) });
  render(<IncidentDetail incidentId="i1" />);
  await waitFor(() => expect(screen.queryByTestId("incident-escalation")).toBeInTheDocument());
  expect(screen.queryByTestId("incident-owners-told")).not.toBeInTheDocument();
});

// #1588, the procedure approvals' second PR (the owner's answer in 7899354199: the record, API and card first, then
// the incident page): staff acting on an incident read the owner's procedure approvals and instructions where they act,
// behind the same disclaimer as the vet lines, whatever CARE_EMERGENCY_PROCEDURES_ENABLED says. Once agreed, the gate
// shows its content without its frame (VetDisclaimerGate); while a text is due, it shows none of it.
const PROCEDURES = {
  set: true, authorized: true, max_amount: 2500, procedures_offered: false,
  approvers: ["owner", "trainers"], surgery_or_referral: "after_reaching_owner",
  referral_hospital: { name: "Valley Equine Hospital", phone: "555-0199" }, transport: "The barn manager.",
  insurance: { insurer: "Mane Mutual", policy_number: "MM-4411", emergency_phone: "555-0123" },
  alternate_contact: { name: "Sam Rivers", phone: "555-0177", relationship: "Sister" },
  euthanasia_if_unreachable: "permitted", euthanasia_wait_minutes: 120, drug_reactions: "Penicillin: hives.",
  aftercare_plan: "Cremation; ashes to the owner.", other_instructions: "Keep the pony with her.",
};
const onIncident = (read) => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockImplementation(async url => ({ data: url.endsWith("/emergency-authorization") ? read : detail({ horse_id: "horse-1" }) }));
  render(<IncidentDetail incidentId="i1" />);
};

test("the incident shows the owner's procedure approvals and instructions once the disclaimer is agreed", async () => {
  onIncident(PROCEDURES);
  // The owner's vet line renders inside the gate with the procedures, so once it shows the gate is open. A missing
  // block or line then fails as an expect in this test, never as a thrown "Unable to find" (8033663351).
  await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  expect(screen.queryByTestId("incident-vet-procedures")).toBeInTheDocument();
  const shown = screen.getByTestId("incident-vet-procedures");
  const line = (id) => within(shown).queryByTestId(`emergency-authorization-procedure-${id}`);
  expect(within(shown).queryByTestId("emergency-authorization-approvers")).toHaveTextContent("The barn's owner or trainers may approve up to USD 2,500.");
  expect(line("surgery")).toHaveTextContent("Surgery or Referral:Only after reaching the owner.");
  expect(line("hospital")).toHaveTextContent("Referral Hospital:Valley Equine Hospital · 555-0199");
  expect(line("transport")).toHaveTextContent("Transport:The barn manager.");
  expect(line("insurance")).toHaveTextContent("Insurance:Mane Mutual · MM-4411 · 555-0123");
  expect(line("alternate")).toHaveTextContent("Alternate Contact:Sam Rivers · 555-0177 · Sister");
  expect(line("euthanasia")).toHaveTextContent("neither the owner nor the alternate contact can be reached after reasonable efforts, and no sooner "
    + "than 2 hours after the first attempt to reach the owner. If the owner or the alternate contact is reached during the wait, they decide.");
  expect(line("aftercare")).toHaveTextContent("After-Care Plan:Cremation; ashes to the owner.");
  expect(line("other")).toHaveTextContent("Other Instructions:Keep the pony with her.");
  expect(line("reactions")).toHaveTextContent("Drug Reactions:Penicillin: hives.");
  // They follow the owner's vet line, as on the card, inside the emergency section.
  expect(screen.getByTestId("incident-vet-authorization").compareDocumentPosition(shown) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByTestId("incident-emergency-contacts")).toContainElement(shown);
});

test("a record saved before the roles reads the clause's default on the incident", async () => {
  onIncident({ set: true, authorized: true, max_amount: 300 });
  // The owner's vet line renders inside the gate with the procedures, so once it shows the gate is open. A missing
  // block or line then fails as an expect in this test, never as a thrown "Unable to find" (8033663351).
  await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  expect(screen.queryByTestId("incident-vet-procedures")).toBeInTheDocument();
  const shown = screen.getByTestId("incident-vet-procedures");
  expect(within(shown).queryByTestId("emergency-authorization-approvers")).toHaveTextContent("Roles not named: the clause's default applies.");
});

test("while the disclaimer is due, the incident shows none of the procedure approvals", async () => {
  const disclaimer = require("../lib/vetDisclaimer");
  const spy = jest.spyOn(disclaimer, "readDisclaimer").mockImplementation(() => Promise.resolve(
    { due: "full", version: "v", paragraphs: ["The full text."], text_sha256: "a".repeat(64) }));
  try {
    onIncident(PROCEDURES);
    await screen.findByTestId("incident-vet-disclaimer-hidden", {}, { timeout: 5000 });
    expect(screen.getByTestId("incident-vet-authorization-gated")).toBeInTheDocument();
    expect(screen.queryByTestId("incident-vet-procedures")).toBeNull();
    expect(screen.queryByText(/Cremation|Valley Equine|Mane Mutual|Sam Rivers|Penicillin|no sooner than/)).toBeNull();
  } finally {
    spy.mockRestore();
  }
});

test("a record with no procedure item adds nothing to the incident", async () => {
  onIncident({ set: true, authorized: false, call_owner_first: true });
  await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  await waitFor(() => expect(screen.queryByTestId("incident-vet-disclaimer-unloaded")).toBeNull());
  expect(screen.queryByTestId("incident-vet-procedures")).toBeNull();
});

test.each([
  ["a lapsed record", { ...PROCEDURES, set: true, state: "lapsed", owner_changed_at: "2026-11-05" }],
  ["the older API's stale response", { ...PROCEDURES, state: "set_before_owner_change" }],
  ["a record not set", { set: false, aftercare_plan: "Seller's plan.", other_instructions: "Seller's note." }],
])("%s shows no procedure approvals on the incident", async (_case, read) => {
  onIncident(read);
  await screen.findByTestId("incident-vet-authorization", {}, { timeout: 5000 });
  expect(screen.queryByTestId("incident-vet-procedures")).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-procedures")).toBeNull();
  expect(screen.queryByText(/Cremation|Seller's plan|Seller's note|Valley Equine|Mane Mutual|Sam Rivers|Penicillin/)).toBeNull();
});
