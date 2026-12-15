// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): the staff composer asks the people chosen to acknowledge, and
// the message says in words that it asked.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Messaging from "./Messaging";
import { api } from "../lib/api";
// What the real routes returned: backend/tests/test_ff28_r009_ack_required.py keeps this file true.
import routes from "./__fixtures__/ack_required_routes.json";

const mockOptions = [];
const mockPreserve = jest.fn();
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: () => {} }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => { mockOptions.push(options); return { ready: true, status: "account", preserve: mockPreserve, complete: jest.fn().mockResolvedValue(true) }; } }));
jest.mock("../components/MessageOutcomes", () => () => null);

const BOX = "Ask each person to acknowledge it";
const clone = value => JSON.parse(JSON.stringify(value));
const scope = { horse: { id: "horse", name: "Juniper" }, context_version: "current", can_require_acknowledgment: true,
  contacts: [{ user_id: "owner", name: "Alex Owner", role: "horse_owner", relation: "owner", required_guardians: [] }] };
let inbox;
beforeEach(() => {
  jest.clearAllMocks(); mockOptions.length = 0; inbox = [];
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [{ id: "horse", name: "Juniper" }] }
    : path === "/messages/recipients" ? scope : path === "/messages" ? inbox : [] }));
  api.post.mockResolvedValue({ data: { id: "message-1" } });
  mockPreserve.mockResolvedValue(true);
});
const fill = () => { fireEvent.change(screen.getByPlaceholderText("Subject"), { target: { value: "Farrier Friday" } }); fireEvent.change(screen.getByPlaceholderText("Message…"), { target: { value: "Please read." } }); };

test("ticked, the send asks the people chosen", async () => {
  render(<Messaging />); fill(); await screen.findByRole("option", { name: "Juniper" });
  await act(async () => { fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } }); });
  fireEvent.click(await screen.findByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.objectContaining({
    horse_id: "horse", selected_recipient_ids: ["owner"], acknowledgment_required: true }), expect.anything()));
});

test("unticked, the send carries no request to acknowledge", async () => {
  render(<Messaging />); fill(); await screen.findByRole("option", { name: "Juniper" });
  await act(async () => { fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } }); });
  fireEvent.click(await screen.findByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.anything(), expect.anything()));
  expect(api.post.mock.calls[0][1].acknowledgment_required).toBeFalsy();
});

// Release order (the lead, #1701 comment 7667143793): a backend below d163aa29 refuses a draft carrying the field, and
// the send waits on that draft write. Not offered, the draft written as it sends never carries it.
test("not offered, the draft written before the send carries no request to acknowledge", async () => {
  const notOffered = { ...scope };
  delete notOffered.can_require_acknowledgment;
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [{ id: "horse", name: "Juniper" }] }
    : path === "/messages/recipients" ? notOffered : path === "/messages" ? inbox : [] }));
  render(<Messaging />); fill(); await screen.findByRole("option", { name: "Juniper" });
  await act(async () => { fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } }); });
  fireEvent.click(await screen.findByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(/Alex Owner/));   // emptied
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(mockPreserve).toHaveBeenCalled());
  // As it is written (JSON, which leaves out a field that is undefined).
  for (const [written] of mockPreserve.mock.calls) expect(JSON.parse(JSON.stringify(written.form))).not.toHaveProperty("acknowledgment_required");
  // Nor did the draft store ever hold it, not even for a render (the lead, #1992 comment 7697677758).
  expect(mockOptions.filter(options => options.adapter === "message_composer").map(options => options.value?.form?.acknowledgment_required)).not.toContain(false);
});

// A draft saved before this change can hold false (the lead, #1992 comment 7697677758). Restored, neither the next draft
// written nor the send carries the field, so a backend below d163aa29 never refuses it.
test("a restored draft holding false: neither the next draft nor the send carries the field", async () => {
  render(<Messaging />);
  await act(async () => [...mockOptions].reverse().find(options => options.adapter === "message_composer").onRestore({ form: {
    subject: "Recovered", body: "Recovered text", visibility: "staff_only", horse_id: "horse", selected_recipient_ids: ["owner"],
    recipient_context_version: "current", acknowledgment_required: false } }));
  await screen.findByLabelText(/Alex Owner/);
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.anything(), expect.anything()));
  for (const [written] of mockPreserve.mock.calls) expect(JSON.parse(JSON.stringify(written.form))).not.toHaveProperty("acknowledgment_required");
  expect(JSON.parse(JSON.stringify(api.post.mock.calls[0][1]))).not.toHaveProperty("acknowledgment_required");
});

test("a recovered draft keeps the tick", async () => {
  render(<Messaging />);
  await act(async () => [...mockOptions].reverse().find(options => options.adapter === "message_composer").onRestore({ form: {
    subject: "Recovered", body: "Recovered text", visibility: "staff_only", horse_id: "horse", selected_recipient_ids: ["owner"],
    recipient_context_version: "current", acknowledgment_required: true } }));
  expect(await screen.findByLabelText(BOX)).toBeChecked();
});

test("a message that asked says so, in words", async () => {
  inbox = [clone(routes.staff_row), { ...clone(routes.staff_row), id: "plain", acknowledgment_required: undefined }];
  delete inbox[1].acknowledgment_required;
  render(<Messaging />);
  expect(await screen.findByTestId(`message-ack-requested-${routes.staff_row.id}`)).toHaveTextContent("Acknowledgment requested");
  expect(screen.queryByTestId("message-ack-requested-plain")).toBeNull();
});
