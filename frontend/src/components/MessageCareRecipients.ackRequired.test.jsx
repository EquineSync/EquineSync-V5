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
function Harness({ initial = {} }) {
  const [form, setForm] = useState({ body: "Retained", ...initial });
  return <><MessageCareRecipients form={form} onChange={change => setForm(current => ({ ...current, ...change }))} requestContext={context} onReady={() => {}} />
    <output data-testid="form">{JSON.stringify(form)}</output></>;
}
const form = () => JSON.parse(screen.getByTestId("form").textContent);
beforeEach(() => {
  jest.clearAllMocks();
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
  expect(form().acknowledgment_required).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

test("without the capability there is no box, and a restored tick is cleared", async () => {
  served = scope(false);
  render(<Harness initial={{ horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "v1", acknowledgment_required: true }} />);
  await screen.findByLabelText(/Alex Owner/);
  expect(screen.queryByLabelText(BOX)).toBeNull();
  await waitFor(() => expect(form().acknowledgment_required).toBe(false));
});

test("removing the last person or changing the horse clears the tick", async () => {
  render(<Harness />); await chooseHorse();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.click(screen.getByLabelText(/Alex Owner/));   // unchosen: nobody left to ask
  expect(form().acknowledgment_required).toBe(false);
  expect(screen.queryByLabelText(BOX)).toBeNull();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.click(screen.getByRole("button", { name: "Remove" }));
  expect(form().acknowledgment_required).toBe(false);
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  fireEvent.click(screen.getByLabelText(BOX));
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "second" } });
  expect(form().acknowledgment_required).toBe(false);
});
