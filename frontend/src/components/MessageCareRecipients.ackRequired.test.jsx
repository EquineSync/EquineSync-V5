// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): staff ask the people they chose to acknowledge a message. The
// box shows only once someone is chosen, and only when the recipients answer says this reader may ask (the switch is on
// and they are barn staff). A tick never outlives the people it was for, or a capability that has gone.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import MessageCareRecipients from "./MessageCareRecipients";
import { api } from "../lib/api";
// What the real route returned: backend/tests/test_ff28_r009_ack_required.py keeps this file true.
import routes from "../pages/__fixtures__/ack_required_routes.json";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const BOX = "Ask each person to acknowledge it";
const context = { _expectedUser: "trainer-1", _expectedBarn: "barn" };
const scope = (asks) => ({ horse: { id: "horse", name: "Juniper" }, context_version: "v1",
  contacts: [{ user_id: "owner", name: "Alex Owner", role: "horse_owner", relation: "owner", required_guardians: [] },
    { user_id: "groom", name: "Care Groom", role: "groom", relation: "assigned_care_staff", required_guardians: [] }],
  ...(asks ? { can_require_acknowledgment: routes.recipients.can_require_acknowledgment } : {}) });
let served;
let held;   // every form rendered: no render may hold false, which a draft written then would carry
function Harness({ initial = {} }) {
  const [form, setForm] = useState({ body: "Retained", ...initial });
  held.push(form.acknowledgment_required);
  return <><MessageCareRecipients form={form} onChange={change => setForm(current => ({ ...current, ...change }))} requestContext={context} onReady={() => {}} />
    <output data-testid="form">{JSON.stringify(form)}</output></>;
}
const form = () => JSON.parse(screen.getByTestId("form").textContent);
beforeEach(() => {
  jest.clearAllMocks();
  held = [];
  served = scope(true);
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts"
    ? { horses: [{ id: "horse", name: "Juniper" }, { id: "second", name: "Birch" }] } : served }));
});
async function chooseHorse(id = "horse") {
  await screen.findByRole("option", { name: "Juniper" });
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: id } });
  await screen.findByLabelText(/Alex Owner/);
}

test("the real route offers it to staff", () => {
  expect(routes.recipients.can_require_acknowledgment).toBe(true);
});

test("the box shows once someone is chosen and sets the field", async () => {
  render(<Harness />); await chooseHorse();
  expect(screen.queryByLabelText(BOX)).toBeNull();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  const box = screen.getByLabelText(BOX);
  expect(box).not.toBeChecked();
  fireEvent.click(box);
  expect(form().acknowledgment_required).toBe(true);
  expect(screen.getByLabelText(BOX)).toBeChecked();
  fireEvent.click(screen.getByLabelText(BOX));
  // Unticked, the field is left out, never written false, not even for a render (the lead, #1992 comment 7697677758).
  expect(form()).not.toHaveProperty("acknowledgment_required");
  expect(screen.getByLabelText(BOX)).not.toBeChecked();
  expect(held).not.toContain(false);
  expect(api.post).not.toHaveBeenCalled();
});

test("without the capability there is no box, and a restored tick is cleared", async () => {
  served = scope(false);
  render(<Harness initial={{ horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "v1", acknowledgment_required: true }} />);
  await screen.findByLabelText(/Alex Owner/);
  expect(screen.queryByLabelText(BOX)).toBeNull();
  // Cleared by leaving the field out, never by writing false (the lead, #1701 comment 7667143793: a backend below
  // d163aa29 refuses a draft carrying the field at all).
  await waitFor(() => expect(form()).not.toHaveProperty("acknowledgment_required"));
});

test("removing the last person or changing the horse clears the tick", async () => {
  render(<Harness />); await chooseHorse();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.click(screen.getByLabelText(/Alex Owner/));   // unchosen: nobody left to ask
  expect(form()).not.toHaveProperty("acknowledgment_required");
  expect(screen.queryByLabelText(BOX)).toBeNull();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  expect(form()).not.toHaveProperty("acknowledgment_required");
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "second" } });
  expect(form()).not.toHaveProperty("acknowledgment_required");
  expect(held).not.toContain(false);
});

// Release order (the lead, #1701 comment 7667143793): with the option not offered (the switch off, or not staff), the
// form never carries the field, whatever is chosen or changed, so a draft written to an older backend is never refused.
test("not offered, choosing a horse and people, emptying the choice and changing horse never add the field", async () => {
  served = scope(false);
  render(<Harness />); await chooseHorse();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "second" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  expect(form()).not.toHaveProperty("acknowledgment_required");
  expect(held).not.toContain(false);
  expect(screen.queryByLabelText(BOX)).toBeNull();
});

// A draft saved before this change can hold false (the lead, #1992 comment 7697677758): false says nothing an absent
// field doesn't, so it is removed whether or not the box is offered, and a tick with no horse to ask about goes too.
test.each([["offered", true], ["not offered", false]])("a restored false is removed (%s)", async (_label, asks) => {
  served = scope(asks);
  render(<Harness initial={{ horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "v1", acknowledgment_required: false }} />);
  await screen.findByLabelText(/Alex Owner/);
  await waitFor(() => expect(form()).not.toHaveProperty("acknowledgment_required"));
});

test("a restored tick with no horse chosen is removed", async () => {
  render(<Harness initial={{ acknowledgment_required: true }} />);
  await screen.findByRole("option", { name: "Juniper" });
  await waitFor(() => expect(form()).not.toHaveProperty("acknowledgment_required"));
});
