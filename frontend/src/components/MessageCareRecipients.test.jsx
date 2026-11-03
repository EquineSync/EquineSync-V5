import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import MessageCareRecipients from "./MessageCareRecipients";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const context = { _expectedUser: "manager", _expectedBarn: "barn" };
const scope = { horse: { id: "horse", name: "Juniper" }, context_version: "current-v1", contacts: [
  { user_id: "owner", name: "Alex Owner", role: "horse_owner", relation: "owner", required_guardians: [] },
  { user_id: "groom", name: "Care Groom", role: "groom", relation: "assigned_care_staff", required_guardians: [] },
  { user_id: "teen", name: "Young Rider", role: "rider", relation: "owner", routing_rule: "guardian_copy", required_guardians: [{ user_id: "guardian", name: "Pat Guardian", role: "parent" }] },
] };
function Harness({ initial = {} }) {
  const [form, setForm] = useState({ body: "Retained text", ...initial }), [ready, setReady] = useState(false);
  return <><MessageCareRecipients form={form} onChange={change => setForm(current => ({ ...current, ...change }))} requestContext={context} onReady={setReady} />
    <output data-testid="form">{JSON.stringify(form)}</output><output data-testid="ready">{String(ready)}</output></>;
}
beforeEach(() => { jest.clearAllMocks(); api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [{ id: "horse", name: "Juniper" }, { id: "second", name: "Birch" }] } : scope })); });
async function chooseHorse() {
  await screen.findByRole("option", { name: "Juniper" });
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } });
  await screen.findByLabelText(/Alex Owner/);
}
test("name, role and horse search only filter current scoped contacts and never send", async () => {
  render(<Harness />); await chooseHorse();
  fireEvent.change(screen.getByLabelText("Search care contacts"), { target: { value: "Alex" } });
  expect(screen.getByLabelText(/Alex Owner/)).toBeInTheDocument(); expect(screen.queryByLabelText(/Care Groom/)).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Search care contacts"), { target: { value: "groom" } });
  expect(screen.getByLabelText(/Care Groom/)).toBeInTheDocument(); expect(screen.queryByLabelText(/Alex Owner/)).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Search care contacts"), { target: { value: "Juniper" } });
  expect(screen.getByLabelText(/Alex Owner/)).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText(/Alex Owner/));
  expect(screen.getByTestId("form")).toHaveTextContent('"selected_recipient_ids":["owner"]');
  expect(screen.getByTestId("ready")).toHaveTextContent("true"); expect(api.post).not.toHaveBeenCalled();
});
test("selecting a minor shows required guardian identity with no private fallback", async () => {
  render(<Harness />); await chooseHorse(); fireEvent.click(screen.getByLabelText(/Young Rider/));
  expect(screen.getByText(/Required guardian: Pat Guardian/)).toBeInTheDocument();
  expect(screen.queryByLabelText(/Pat Guardian/)).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});
test("a recovered selected audience requires explicit review of its fresh context", async () => {
  render(<Harness initial={{ horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "old-version" }} />);
  await screen.findByRole("button", { name: "Confirm current recipients" });
  expect(screen.getByTestId("ready")).toHaveTextContent("false"); expect(screen.getByTestId("form")).toHaveTextContent("Retained text");
  fireEvent.click(screen.getByRole("button", { name: "Confirm current recipients" }));
  expect(screen.getByTestId("ready")).toHaveTextContent("true"); expect(api.post).not.toHaveBeenCalled();
});
test("unavailable selected contact remains held without being replaced by a similar person", async () => {
  render(<Harness initial={{ horse_id: "horse", selected_recipient_ids: ["missing"], recipient_context_version: "old-version" }} />);
  await screen.findByText("Previously selected contact unavailable");
  expect(screen.getByRole("button", { name: "Confirm current recipients" })).toBeDisabled();
  expect(screen.getByTestId("ready")).toHaveTextContent("false"); expect(api.post).not.toHaveBeenCalled();
});
test("late contacts from an old horse cannot repaint the new context or select recipients", async () => {
  let resolveOld;
  api.get.mockImplementation((path, config) => path === "/messages/recipient-contexts" ? Promise.resolve({ data: { horses: [{ id: "horse", name: "Juniper" }, { id: "second", name: "Birch" }] } })
    : config.params.horse_id === "horse" ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve({ data: { horse: { id: "second", name: "Birch" }, context_version: "v2", contacts: [] } }));
  render(<Harness />); await screen.findByRole("option", { name: "Juniper" });
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } });
  await waitFor(() => expect(resolveOld).toBeDefined());
  fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "second" } });
  await screen.findByText(/No matching eligible care contacts/);
  await act(async () => resolveOld({ data: scope }));
  expect(screen.queryByLabelText(/Alex Owner/)).not.toBeInTheDocument();
  expect(screen.getByTestId("form")).toHaveTextContent('"horse_id":"second"'); expect(screen.getByTestId("ready")).toHaveTextContent("false");
});


test("sealing the private context hides names and ignores a late contact response", async () => {
  let resolve;
  api.get.mockImplementation(path => path === "/messages/recipient-contexts" ? Promise.resolve({ data: { horses: [{ id: "horse", name: "Juniper" }] } }) : new Promise(done => { resolve = done; }));
  const change = jest.fn(), ready = jest.fn();
  const view = render(<MessageCareRecipients form={{ horse_id: "horse" }} onChange={change} requestContext={context} onReady={ready} enabled />);
  await waitFor(() => expect(resolve).toBeDefined());
  view.rerender(<MessageCareRecipients form={{ horse_id: "horse" }} onChange={change} requestContext={context} onReady={ready} enabled={false} />);
  await act(async () => resolve({ data: scope }));
  expect(screen.queryByLabelText(/Alex Owner/)).not.toBeInTheDocument();
  expect(screen.queryByRole("option", { name: "Juniper" })).not.toBeInTheDocument();
  expect(ready).toHaveBeenLastCalledWith(false);
});
test("C47: a minor offered through their guardian says so and names the guardian", async () => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [{ id: "horse", name: "Juniper" }] }
    : { ...scope, contacts: scope.contacts.map(c => c.user_id === "teen" ? { ...c, through_guardian: true } : c) } }));
  render(<Harness />); await chooseHorse();
  expect(screen.getByTestId("care-contact-through-guardian-teen")).toHaveTextContent("you message their guardian: Pat Guardian");
});
