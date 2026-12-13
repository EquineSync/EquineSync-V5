// FF-30-R002 PR B, review 11: after "Offer in the app" the button gives way to the line saying it was offered; focus
// that went with the button lands there, once, only if the person is still here, and never after a reload that failed.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import AcknowledgementOffer from "./AcknowledgementOffer";

const base = { id: "r1", display_name: "Arena rules", workflow_kind: "in_house_acknowledgement", minor_status: "adult",
  subject_user_id: "owner" };
const offered = { ...base, acknowledgement: { state: "offered", version: 2 } };
const LINE = "Offered in the app (version 2). Waiting for them to accept or refuse it.";

function mount() {
  let props = { request: base, enabled: true, onOffered: jest.fn(() => Promise.resolve()) };
  const view = render(<><AcknowledgementOffer {...props} /><button type="button">Refresh</button></>);
  const update = next => { props = { ...props, ...next }; view.rerender(<><AcknowledgementOffer {...props} /><button type="button">Refresh</button></>); };
  return { update, setOnOffered: fn => { props.onOffered = fn; update({}); } };
}

beforeEach(() => jest.clearAllMocks());

test("an offer whose reload failed never moves focus later, when another reload brings it in", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { update } = mount();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  document.activeElement.blur();
  await act(async () => { update({ request: offered }); });
  expect(screen.getByText(LINE)).not.toHaveFocus();
});

test("someone who moved to another control while offering keeps it", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  const refresh = screen.getByRole("button", { name: "Refresh" });
  refresh.focus();
  await act(async () => { update({ request: offered }); reload(); });
  expect(refresh).toHaveFocus();
});

test("someone who pointed elsewhere while offering is never pulled back", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  fireEvent.pointerDown(document.body);
  await act(async () => { update({ request: offered }); reload(); });
  expect(screen.getByText(LINE)).not.toHaveFocus();
});

test("focus moves to the offered line once, and a later reload never moves it again", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  await act(async () => { update({ request: offered }); reload(); });
  expect(screen.getByText(LINE)).toHaveFocus();
  document.activeElement.blur();
  await act(async () => { update({ request: { ...offered, acknowledgement: { state: "accepted", version: 2 } } }); });
  expect(document.body).toHaveFocus();
});

test("an offer already made elsewhere reads the list again, and says so meanwhile", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_offered",
    message: "This acknowledgement has already been offered." } } } });
  const onOffered = jest.fn(() => Promise.resolve());
  render(<AcknowledgementOffer request={base} enabled onOffered={onOffered} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  expect(onOffered).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("alert")).toHaveTextContent("This acknowledgement has already been offered.");
});

test("an offer already made elsewhere moves focus, as an offer made here does, to the line the reload brings", async () => {
  let reload;
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_offered",
    message: "This acknowledgement has already been offered." } } } });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  const button = screen.getByRole("button", { name: "Offer in the app: Arena rules" });
  button.focus();
  await act(async () => { fireEvent.click(button); });
  await act(async () => { update({ request: offered }); reload(); });
  expect(screen.getByText(LINE)).toHaveFocus();
});

test("a lone modifier key pressed while offering never counts as leaving", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key: "Control" });
  await act(async () => { update({ request: offered }); reload(); });
  expect(screen.getByText(LINE)).toHaveFocus();
});

test("any other key pressed outside while offering counts as leaving", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key: "Tab" });
  await act(async () => { update({ request: offered }); reload(); });
  expect(screen.getByText(LINE)).not.toHaveFocus();
});
