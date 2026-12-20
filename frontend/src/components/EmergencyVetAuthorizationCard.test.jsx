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
import EmergencyVetAuthorizationCard, { authorizationSummary, effectiveAuthorization } from "./EmergencyVetAuthorizationCard";

test("the owner sets an amount and conditions", async () => {
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: false } });
  api.put.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 2500, currency: "USD", call_owner_first: true, conditions: "Colic", updated_at: "2026-09-23", updated_by_name: "Olive" } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("No emergency authorization on file");
  fireEvent.click(screen.getByTestId("emergency-authorization-edit"));
  fireEvent.change(screen.getByTestId("emergency-authorization-amount"), { target: { value: "2500" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-conditions"), { target: { value: "Colic" } });
  expect(screen.getByTestId("emergency-authorization-save")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("I reviewed this authorization and want to save it."));
  api.get.mockResolvedValue({ data: { horse_id: "h1", can_edit: true, set: true, authorized: true, max_amount: 2500, currency: "USD", call_owner_first: true, conditions: "Colic" } });
  fireEvent.click(screen.getByTestId("emergency-authorization-save"));
  await waitFor(() => expect(mockCareExecute).toHaveBeenCalledWith("save", expect.objectContaining({ authorized: true, max_amount: "2500", conditions: "Colic", call_owner_first: true })));
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("Authorized up to USD 2,500, try the owner first · Colic");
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

test("straight after a save the card doesn't say a draft is waiting", async () => {
  mockRecovery.current = { status: "account" };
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
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("No emergency authorization on file");
  expect(screen.queryByTestId("emergency-authorization-set-by")).toBeNull();
  expect(screen.queryByTestId("emergency-authorization-stale")).toBeNull();
  expect(screen.getByTestId("emergency-authorization-edit")).toHaveTextContent("Set authorization");
});

// FF-10-R009: a failed read says the authorization may still be on file; a refusal or the editor's own context change
// shows nothing, as before.
test("a read that failed says so and offers to try again", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 503 } });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-unloaded")).toHaveTextContent("could not be loaded, so it may still be on file");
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
