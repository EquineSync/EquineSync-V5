// G1 WS-E (HLF-116): the owner sets the authorization; staff read the summary.
import React from "react";
const mockCareExecute = jest.fn();
const mockRecovery = { current: { status: "inactive" } };
const mockOptions = { current: null };
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => (mockOptions.current = options, {
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: mockRecovery.current, requestConfig: {}, capture: () => () => true,
  guardLeave: action => action(), execute: async (action, data) => { const result = await mockCareExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
}) }));
beforeEach(() => { mockCareExecute.mockReset(); mockCareExecute.mockResolvedValue({ data: { ok: true } }); mockRecovery.current = { status: "inactive" }; });

import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/vetDisclaimer", () => ({ readDisclaimer: () => Promise.resolve({ due: null, version: "v", paragraphs: [], text_sha256: null }), agreeToDisclaimer: jest.fn(), textChanged: () => false }));   // #1588: agreed (VetDisclaimerGate.test.jsx covers the gate)
import { api } from "../lib/api";
import { toast } from "sonner";
import EmergencyVetAuthorizationCard, { VET_CAP, authorizationSummary, effectiveAuthorization, vetLine, withVetLists } from "./EmergencyVetAuthorizationCard";

test("the owner sets an amount and conditions", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: false } });
  api.put.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 2500, currency: "USD", call_owner_first: true, conditions: "Colic", updated_at: "2026-09-23", updated_by_name: "Olive" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("No Authorization Record on file");
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  fireEvent.change(screen.getByTestId("emergency-authorization-amount"), { target: { value: "2500" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-conditions"), { target: { value: "Colic" } });
  expect(screen.getByTestId("emergency-authorization-save")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 2500, currency: "USD", call_owner_first: true, conditions: "Colic" } });
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", expect.objectContaining({ authorized: true, max_amount: "2500", conditions: "Colic", call_owner_first: true })));
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("Authorized up to USD 2,500, try the owner first · Colic");
  // #1588: the record's name is "Authorization Record", in the toast and in the editor's own label.
  expect(toast.success).toHaveBeenCalledWith("Authorization Record saved");
  expect(mockOptions.current.label).toBe("Authorization Record");
});

test("staff see the summary and no edit control; the summary reads the three states", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: false, set: true, authorized: false } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("has not authorized treatment");
  expect(screen.queryByTestId("emergency-authorization-edit")).not.toBeInTheDocument();
  expect(authorizationSummary({ set: true, authorized: true, max_amount: 800, currency: "USD", call_owner_first: false })).toBe("Authorized up to USD 800, no need to reach the owner first");
});

const onFile = { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 100 };
const saveOnce = async () => {
  api.get.mockResolvedValue({ data: onFile });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByTestId("emergency-authorization-save")).toBeNull());
};

test.each(["completed", "preparing"])("straight after a save the card says nothing while its copy is %s", async (status) => {
  mockRecovery.current = { status };
  await saveOnce();
  expect(screen.queryByTestId("care-editor-recovery")).toBeNull();
});

test("a problem with the draft still shows straight after a save", async () => {
  mockRecovery.current = { status: "device", error: "Account synchronization needs attention." };
  await saveOnce();
  expect(screen.getByTestId("care-editor-recovery")).toHaveTextContent("Account synchronization needs attention.");
});

test.each(["account", "device", "conflict", "locked"])("a closed card nobody just saved shows a %s draft: it may be one they kept", async (status) => {
  mockRecovery.current = { status };
  api.get.mockResolvedValue({ data: onFile });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await screen.findByTestId("emergency-authorization-summary");
  expect(screen.getByTestId("care-editor-recovery")).toBeInTheDocument();
});

test("a closed card with nothing held says nothing about a draft", async () => {
  mockRecovery.current = { status: "ready" };
  api.get.mockResolvedValue({ data: onFile });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await screen.findByTestId("emergency-authorization-summary");
  expect(screen.queryByTestId("care-editor-recovery")).toBeNull();
});

test("a draft kept after reopening a saved card stays visible once it's closed", async () => {
  mockRecovery.current = { status: "account" };
  await saveOnce();
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  expect(screen.getByTestId("care-editor-recovery")).toHaveTextContent("Private draft saved to your account");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByTestId("care-editor-recovery")).toBeInTheDocument();
});

test("a draft restored after a save stays visible once it's closed", async () => {
  mockRecovery.current = { status: "account" };
  await saveOnce();
  act(() => mockOptions.current.onRestore());
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByTestId("care-editor-recovery")).toBeInTheDocument();
});

// FF-10-R008 slice 1: the read carries `state` only where CARE_EMERGENCY_AUTHORITY_ENABLED is on.
const set = { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 300, currency: "USD", updated_at: "2026-11-01", updated_by_name: "Gail" };

test("with the switch off the card says who set it as before, and nothing more", async () => {
  api.get.mockResolvedValue({ data: { ...set, set_as: "guardian" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-set-by")).toHaveTextContent(/^Set 2026-11-01 by Gail$/);
  expect(screen.queryByTestId("emergency-authorization-stale")).toBeNull();
  expect(screen.getByTestId("emergency-authorization-edit")).toHaveTextContent("Update");
});

test.each([["guardian", "Set 2026-11-01 by Gail as the owner's guardian"], ["owner", "Set 2026-11-01 by Gail as the owner"],
  [null, "Set 2026-11-01 by Gail"]])("the card says in what capacity it was set (%s)", async (setAs, line) => {
  api.get.mockResolvedValue({ data: { ...set, state: "set", set_as: setAs } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-set-by")).toHaveTextContent(new RegExp(`^${line}$`));
  expect(screen.queryByTestId("emergency-authorization-stale")).toBeNull();
});

test.each([
  ["a confirmed change of owner", { state: "lapsed", owner_change_confirmed: true }, true],
  ["a co-owner change or merge without confirmation", { state: "lapsed", owner_change_confirmed: false }, false],
  ["an older instruction ended by a later ownership stamp (worded as a change of owner without confirmation)", { state: "lapsed" }, false],
  ["the older API's stale response", { state: "set_before_owner_change" }, false],
])("the card explains %s without reusing the ended instruction", async (_case, lapse, confirmed) => {
  api.get.mockResolvedValue({ data: { ...set, ...lapse, owner_changed_at: "2026-11-05", preferred_vet: "Former vet", notes: "Private instructions" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByRole("heading", { name: "Authorization Record" })).toBeInTheDocument();
  const summary = screen.getByTestId("emergency-authorization-summary");
  expect(summary).toHaveTextContent(/reach the current owner before treatment/i);
  if (confirmed) {
    expect(summary).toHaveTextContent(/new owner/i);
    expect(screen.getByTestId("emergency-authorization-stale")).toHaveTextContent("Ownership changed on 2026-11-05");
  } else {
    expect(summary).toHaveTextContent(/owner needs to set a fresh authorization/i);
    expect(screen.queryByText(/new owner|ownership changed|2026-11-05/i)).toBeNull();
  }
  expect(screen.queryByText(/USD 300|Former vet|Private instructions/)).toBeNull();
  expect(screen.queryByText(/^authorized$/i)).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-set-by")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Set authorization" }));
  expect(screen.getByTestId("emergency-authorization-amount")).toHaveValue("");
});

test("a staff reader sees the lapse without a control to replace it", async () => {
  api.get.mockResolvedValue({ data: { ...set, can_edit: false, set: false, state: "lapsed", owner_change_confirmed: true, owner_changed_at: "2026-11-05" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent(/new owner/i);
  expect(screen.queryByTestId("emergency-authorization-edit")).toBeNull();
});

test("with the switch on, a setter no longer named reads as such, and nothing set says so", async () => {
  api.get.mockResolvedValue({ data: { ...set, updated_by_name: null, state: "set", set_as: "owner" } });
  const { unmount } = render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-set-by")).toHaveTextContent(/^Set 2026-11-01 by someone no longer named as the owner$/);
  unmount();
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: false, state: "not_set", set_as: null } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("No Authorization Record on file");
  expect(screen.queryByTestId("emergency-authorization-set-by")).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-stale")).toBeNull();
  expect(screen.getByTestId("emergency-authorization-edit")).toHaveTextContent("Set authorization");
});

// FF-10-R009: a failed read says the authorization may still be on file; a refusal or the editor's own context change
// shows nothing, as before.
test("a read that failed says so and offers to try again", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 503 } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-unloaded")).toHaveTextContent("Your Authorization Record could not be loaded, so it may still be on file");
  api.get.mockResolvedValueOnce({ data: { ...set } });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("Authorized up to USD 300");
  expect(screen.queryByTestId("emergency-authorization-unloaded")).toBeNull();
});

test.each([["a refusal", { response: { status: 403 } }], ["no such horse for this reader", { response: { status: 404 } }],
  ["the editor's context changing", new Error("This editor's context changed.")]])("%s shows nothing", async (_, err) => {
  api.get.mockRejectedValueOnce(err);
  const { container } = render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
});

test("a request that got no answer counts as a failed read; a plain error without one does not", async () => {
  api.get.mockRejectedValueOnce(Object.assign(new Error("timeout"), { isAxiosError: true, request: {} }));
  const first = render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-unloaded")).toBeInTheDocument();
  first.unmount();
  api.get.mockRejectedValueOnce(new Error("Network Error"));   // not from the request itself: shows nothing, as before
  const { container } = render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
});

test("Try again can't be pressed twice while its read is out", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  const again = await screen.findByRole("button", { name: "Try again" });
  let answer;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  fireEvent.click(again);
  expect(screen.getByRole("button", { name: "Trying again…" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Trying again…" }));
  expect(api.get).toHaveBeenCalledTimes(2);   // the first read and one read again
  await act(async () => { answer({ data: { ...set } }); });
  expect(await screen.findByTestId("emergency-authorization-summary")).toBeInTheDocument();
});

// #1597 paragraph 10: with CARE_EMERGENCY_CLAUSE_ENABLED on (the read says clause_choice_offered), the owner chooses which
// emergency care clause applies where the horse's barn and trainer both have one, and staff read the choice.
const offered = { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 100, clause_choice_offered: true, clause_applies: null };

test("the owner chooses which emergency care clause applies, and it is saved with the authorization", async () => {
  api.get.mockResolvedValue({ data: offered });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-clause")).toHaveTextContent(
    "Where the barn and the trainer both have an emergency care clause for this horse, the trainer's applies: the owner hasn't chosen.");
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  expect(screen.getByTestId("emergency-authorization-clause-barn")).not.toBeChecked();
  expect(screen.getByTestId("emergency-authorization-clause-trainer")).not.toBeChecked();
  fireEvent.click(screen.getByTestId("emergency-authorization-clause-barn"));
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", expect.objectContaining({ clause_applies: "barn" })));
});

test.each([["barn", "the barn's applies: the owner's choice."], ["trainer", "the trainer's applies: the owner's choice."]])(
  "staff read the owner's choice of the %s's clause", async (choice, words) => {
    api.get.mockResolvedValue({ data: { ...offered, can_edit: false, clause_applies: choice } });
    render(<EmergencyVetAuthorizationCard horseId="h1" />);
    expect(await screen.findByTestId("emergency-authorization-clause")).toHaveTextContent(words);
  });

test("with the clause switched off nothing about it is shown or sent", async () => {
  api.get.mockResolvedValue({ data: onFile });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toBeInTheDocument();
  expect(screen.queryByTestId("emergency-authorization-clause")).toBeNull();          // the read
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  expect(screen.queryByTestId("emergency-authorization-clause-barn")).toBeNull();     // the form
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  expect(mockCareExecute.mock.calls[0][1]).not.toHaveProperty("clause_applies");
});

test("a lapsed authorization still offers the choice to the new owner, without the old one's", () => {
  expect(effectiveAuthorization({ horse_id: "h1", can_edit: true, state: "lapsed", set: false, clause_choice_offered: true,
    clause_applies: "barn" })).toEqual(expect.objectContaining({ clause_choice_offered: true }));
  expect(effectiveAuthorization({ horse_id: "h1", state: "lapsed", clause_choice_offered: true, clause_applies: "barn" }))
    .not.toHaveProperty("clause_applies");
});

// #1588: with CARE_EMERGENCY_VET_LISTS_ENABLED on (the read says vet_lists_offered), the owner lists the vets staff may call
// and the vets staff must never call. A list already stored shows whatever the switch says; staff who see the record read both.
const ADA = { name: "Dr Ada Hart", practice: "Hart Equine", phone: "555-0100" };
const BO = { name: "Dr Bo Kerr", practice: null, phone: null };
const listsOn = { ...onFile, vet_lists_offered: true };

test("the owner lists approved and excluded vets, and they are saved with the authorization; empty rows are left out", async () => {
  api.get.mockResolvedValue({ data: listsOn });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  expect(screen.getByTestId("emergency-authorization-approved-vets")).toHaveTextContent("Approved Vets");
  expect(screen.getByTestId("emergency-authorization-excluded-vets")).toHaveTextContent("Excluded Vets");
  fireEvent.click(screen.getByTestId("emergency-authorization-approved-add"));
  fireEvent.change(screen.getByTestId("emergency-authorization-approved-vet-0-name"), { target: { value: ADA.name } });
  fireEvent.change(screen.getByTestId("emergency-authorization-approved-vet-0-practice"), { target: { value: ADA.practice } });
  fireEvent.change(screen.getByTestId("emergency-authorization-approved-vet-0-phone"), { target: { value: ADA.phone } });
  fireEvent.click(screen.getByTestId("emergency-authorization-approved-add"));                     // a row left empty
  fireEvent.click(screen.getByTestId("emergency-authorization-excluded-add"));
  fireEvent.change(screen.getByTestId("emergency-authorization-excluded-vet-0-name"), { target: { value: BO.name } });
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  const sent = mockCareExecute.mock.calls[0][1];
  expect(sent.approved_vets).toEqual([ADA]);
  expect(sent.excluded_vets).toEqual([{ name: BO.name, practice: "", phone: "" }]);
});

test("Update opens with the stored lists, a row can be removed, and Add Vet stops at ten", async () => {
  api.get.mockResolvedValue({ data: { ...listsOn, approved_vets: [ADA], excluded_vets: [BO] } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  expect(screen.getByTestId("emergency-authorization-approved-vet-0-name")).toHaveValue(ADA.name);
  expect(screen.getByTestId("emergency-authorization-approved-vet-0-phone")).toHaveValue(ADA.phone);
  expect(screen.getByTestId("emergency-authorization-excluded-vet-0-name")).toHaveValue(BO.name);
  expect(screen.getByTestId("emergency-authorization-excluded-vet-0-phone")).toHaveValue("");
  fireEvent.click(screen.getByTestId("emergency-authorization-excluded-vet-0-remove"));
  expect(screen.queryByTestId("emergency-authorization-excluded-vet-0-name")).toBeNull();
  const add = screen.getByTestId("emergency-authorization-approved-add");
  for (let i = 1; i < VET_CAP; i += 1) fireEvent.click(add);
  expect(screen.getByTestId(`emergency-authorization-approved-vet-${VET_CAP - 1}-name`)).toBeInTheDocument();
  expect(add).toBeDisabled();
  expect(screen.getByTestId("emergency-authorization-approved-vets")).toHaveTextContent(`Approved Vets holds at most ${VET_CAP} vets.`);
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  expect(mockCareExecute.mock.calls[0][1].approved_vets).toEqual([ADA]);       // nine rows left empty are not sent
  expect(mockCareExecute.mock.calls[0][1].excluded_vets).toEqual([]);           // the removed vet is gone
});

test.each([["on", listsOn], ["off", onFile]])("with the switch %s staff read both stored lists", async (_switch, read) => {
  api.get.mockResolvedValue({ data: { ...read, can_edit: false, approved_vets: [ADA], excluded_vets: [BO] } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-approved-list")).toHaveTextContent("Approved Vets");
  expect(screen.getByTestId("emergency-authorization-approved-list")).toHaveTextContent("Dr Ada Hart · Hart Equine · 555-0100");
  expect(screen.getByTestId("emergency-authorization-excluded-list")).toHaveTextContent("Excluded Vets");
  expect(screen.getByTestId("emergency-authorization-excluded-list")).toHaveTextContent("Dr Bo Kerr");
});

test("empty lists, or none stored, show no list", async () => {
  api.get.mockResolvedValue({ data: { ...listsOn, approved_vets: [], excluded_vets: [] } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await screen.findByTestId("emergency-authorization-summary");
  expect(screen.queryByTestId("emergency-authorization-approved-list")).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-excluded-list")).toBeNull();
});

test("with the switch off the form offers no lists and sends none, so the stored lists stay as they are", async () => {
  api.get.mockResolvedValue({ data: { ...onFile, approved_vets: [ADA], excluded_vets: [BO] } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  expect(screen.queryByTestId("emergency-authorization-approved-vets")).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-excluded-vets")).toBeNull();
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  expect(mockCareExecute.mock.calls[0][1]).not.toHaveProperty("approved_vets");
  expect(mockCareExecute.mock.calls[0][1]).not.toHaveProperty("excluded_vets");
  expect(withVetLists({ authorized: true, approved_vets: [ADA] }, false)).toEqual({ authorized: true });  // a restored draft's too
});

test("while the lists are offered a save sends the lists the form holds, without empty rows, and no list it doesn't hold", () => {
  const blank = { name: " ", practice: "", phone: "" };
  expect(withVetLists({ authorized: true, approved_vets: [ADA, blank], excluded_vets: [] }, true))
    .toEqual({ authorized: true, approved_vets: [ADA], excluded_vets: [] });       // an emptied list is sent empty, and clears
  expect(withVetLists({ authorized: true }, true)).toEqual({ authorized: true });  // a draft from before they were offered
  expect(withVetLists({ authorized: true, excluded_vets: [BO] }, true)).toEqual({ authorized: true, excluded_vets: [BO] });
});

test("a lapsed authorization offers the lists to the new owner without the old one's", () => {
  const lapsed = effectiveAuthorization({ horse_id: "h1", state: "lapsed", vet_lists_offered: true, approved_vets: [ADA], excluded_vets: [BO] });
  expect(lapsed).toEqual(expect.objectContaining({ vet_lists_offered: true }));
  expect(lapsed).not.toHaveProperty("approved_vets");
  expect(lapsed).not.toHaveProperty("excluded_vets");
  expect(vetLine(ADA)).toBe("Dr Ada Hart · Hart Equine · 555-0100");
  expect(vetLine(BO)).toBe("Dr Bo Kerr");
});

// #1588: with CARE_EMERGENCY_PROCEDURES_ENABLED on (the read says procedures_offered), the owner names who may approve up
// to the amount and the procedure items. What is stored shows whatever the switch says, to everyone who reads the record.
const HOSPITAL = { name: "Hill Equine Hospital", phone: "555-0199" };
const INSURANCE = { insurer: "Pasture Mutual", policy_number: "PM-42", emergency_phone: "555-0123" };
const ALTERNATE = { name: "Sam Reed", phone: "555-0142", relationship: "Sister" };
const proceduresOn = { ...onFile, procedures_offered: true };

test("with the procedure approvals offered, the owner sets them and they are saved with the authorization", async () => {
  api.get.mockResolvedValue({ data: { ...proceduresOn, approvers: ["owner"], insurance: INSURANCE } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  expect(screen.getByTestId("emergency-authorization-procedures-form")).toHaveTextContent("Procedure Approvals");
  expect(screen.getByTestId("emergency-authorization-approver-owner")).toBeChecked();             // as stored
  expect(screen.getByTestId("emergency-authorization-insurance-insurer")).toHaveValue("Pasture Mutual");
  fireEvent.click(screen.getByTestId("emergency-authorization-approver-trainers"));
  fireEvent.change(screen.getByTestId("emergency-authorization-surgery_or_referral"), { target: { value: "after_reaching_owner" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-euthanasia_if_unreachable"), { target: { value: "not_permitted" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-referral_hospital-name"), { target: { value: HOSPITAL.name } });
  fireEvent.change(screen.getByTestId("emergency-authorization-referral_hospital-phone"), { target: { value: HOSPITAL.phone } });
  fireEvent.change(screen.getByTestId("emergency-authorization-alternate_contact-name"), { target: { value: ALTERNATE.name } });
  fireEvent.change(screen.getByTestId("emergency-authorization-alternate_contact-phone"), { target: { value: ALTERNATE.phone } });
  fireEvent.change(screen.getByTestId("emergency-authorization-alternate_contact-relationship"), { target: { value: ALTERNATE.relationship } });
  fireEvent.change(screen.getByTestId("emergency-authorization-transport"), { target: { value: "Barn trailer, with the manager" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-drug_reactions"), { target: { value: "Hives after penicillin" } });
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  const sent = mockCareExecute.mock.calls[0][1];
  expect(sent).toEqual(expect.objectContaining({
    authorized: true, approvers: ["owner", "trainers"], surgery_or_referral: "after_reaching_owner",
    euthanasia_if_unreachable: "not_permitted", referral_hospital: HOSPITAL, insurance: INSURANCE, alternate_contact: ALTERNATE,
    transport: "Barn trailer, with the manager", drug_reactions: "Hives after penicillin",
  }));
});

test("with the switch off the form offers no procedure items and sends none, so the stored ones stay; they still show", async () => {
  api.get.mockResolvedValue({ data: { ...onFile, max_amount: 2500, currency: "USD", approvers: ["manager"], insurance: INSURANCE } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-approvers")).toHaveTextContent("The barn's manager may approve up to USD 2,500.");
  expect(screen.getByTestId("emergency-authorization-procedure-insurance")).toHaveTextContent("Pasture Mutual · PM-42 · 555-0123");
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  expect(screen.queryByTestId("emergency-authorization-procedures-form")).toBeNull();
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  const sent = mockCareExecute.mock.calls[0][1];
  for (const key of ["approvers", "insurance", "surgery_or_referral", "alternate_contact"]) expect(sent).not.toHaveProperty(key);
});

test("staff who read the record see every stored item, the insurance and the alternate contact included", async () => {
  api.get.mockResolvedValue({ data: { ...onFile, can_edit: false, max_amount: 800, currency: "USD", approvers: ["owner", "manager", "trainers"],
    surgery_or_referral: "not_allowed", referral_hospital: HOSPITAL, transport: "Owner hauls", insurance: INSURANCE,
    alternate_contact: ALTERNATE, euthanasia_if_unreachable: "permitted", drug_reactions: "None known" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-approvers")).toHaveTextContent("The barn's owner, manager or trainers may approve up to USD 800.");
  expect(screen.getByTestId("emergency-authorization-procedure-surgery")).toHaveTextContent("Not allowed without the owner's consent.");
  expect(screen.getByTestId("emergency-authorization-procedure-hospital")).toHaveTextContent("Hill Equine Hospital · 555-0199");
  expect(screen.getByTestId("emergency-authorization-procedure-transport")).toHaveTextContent("Owner hauls");
  expect(screen.getByTestId("emergency-authorization-procedure-insurance")).toHaveTextContent("Pasture Mutual");
  expect(screen.getByTestId("emergency-authorization-procedure-alternate")).toHaveTextContent("Sam Reed · 555-0142 · Sister");
  expect(screen.getByTestId("emergency-authorization-procedure-euthanasia")).toHaveTextContent(
    "Permitted only if the attending veterinarian determines in writing that it is necessary to end severe suffering, and "
    + "neither the owner nor the alternate contact can be reached after reasonable efforts.");
  expect(screen.getByTestId("emergency-authorization-procedure-reactions")).toHaveTextContent("None known");
  expect(screen.queryByTestId("emergency-authorization-edit")).toBeNull();
});

test("a lapsed authorization offers the procedure approvals to the new owner without the old one's", () => {
  const lapsed = effectiveAuthorization({ horse_id: "h1", state: "lapsed", procedures_offered: true, approvers: ["owner"], insurance: INSURANCE,
    alternate_contact: ALTERNATE });
  expect(lapsed).toEqual(expect.objectContaining({ procedures_offered: true }));
  for (const key of ["approvers", "insurance", "alternate_contact"]) expect(lapsed).not.toHaveProperty(key);
});

// The lead's 8022975030 on #1588: the owner's own instructions travel with the procedure approvals.
test("the owner adds a wait, an after-care plan and other instructions, and staff read them back", async () => {
  api.get.mockResolvedValue({ data: { ...proceduresOn, approvers: ["owner"] } });
  const { unmount } = render(<EmergencyVetAuthorizationCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("emergency-authorization-edit"));
  fireEvent.change(screen.getByTestId("emergency-authorization-euthanasia_if_unreachable"), { target: { value: "permitted" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-euthanasia_wait_minutes"), { target: { value: "60" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-aftercare_plan"), { target: { value: "Cremation; ashes to the owner." } });
  fireEvent.change(screen.getByTestId("emergency-authorization-other_instructions"), { target: { value: "Keep the pony with her." } });
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalled());
  expect(mockCareExecute.mock.calls[0][1]).toEqual(expect.objectContaining({
    euthanasia_if_unreachable: "permitted", euthanasia_wait_minutes: "60",
    aftercare_plan: "Cremation; ashes to the owner.", other_instructions: "Keep the pony with her.",
  }));
  unmount();
  api.get.mockResolvedValue({ data: { ...onFile, can_edit: false, euthanasia_if_unreachable: "permitted", euthanasia_wait_minutes: 60,
    aftercare_plan: "Cremation; ashes to the owner.", other_instructions: "Keep the pony with her." } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-procedure-euthanasia")).toHaveTextContent("no sooner than 1 hour after the first attempt to reach the owner");
  expect(screen.getByTestId("emergency-authorization-procedure-aftercare")).toHaveTextContent("Cremation; ashes to the owner.");
  expect(screen.getByTestId("emergency-authorization-procedure-other")).toHaveTextContent("Keep the pony with her.");
});
