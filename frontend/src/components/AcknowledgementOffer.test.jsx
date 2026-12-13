// FF-30-R002 PR B, review 11: after "Offer in the app" the button gives way to the line saying it was offered; focus
// that went with the button lands there, once, only if the person is still here, and never after a reload that failed.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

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

test("Tab pressed outside while offering counts as leaving", async () => {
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

// Lead's review of #1950, item 1: an offer whose notice couldn't be written says so, in words, and management can tell
// the person again from here; once told, the line says where it stands and focus that went with the button lands there.
const notTold = { ...base, acknowledgement: { state: "offered", version: 2, told: false } };
const told = { ...base, acknowledgement: { state: "offered", version: 2, told: true } };
const NOT_TOLD = "They haven't been told in the app yet: the notice couldn't be sent.";

test("an offer whose notice couldn't be sent says so, and Tell them in the app tells them", async () => {
  api.post.mockResolvedValue({ data: { acknowledgement: { state: "offered", version: 2, told: true } } });
  const { update, setOnOffered } = mount();
  await act(async () => { update({ request: notTold }); });
  // In the line itself, so whoever is taken there hears it (review 2).
  expect(screen.getByRole("status")).toHaveTextContent(`${LINE} ${NOT_TOLD}`);
  setOnOffered(() => { update({ request: told }); return Promise.resolve(); });   // the reload brings "told"
  const button = screen.getByRole("button", { name: "Tell them in the app: Arena rules" });
  button.focus();
  await act(async () => { fireEvent.click(button); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/r1/acknowledgement-notice");
  expect(screen.queryByText(new RegExp(NOT_TOLD))).toBeNull();
  expect(screen.queryByRole("button", { name: /Tell them in the app/ })).toBeNull();
  await waitFor(() => expect(screen.getByText(LINE)).toHaveFocus());
});

test("a notice told already, or an offer from before this was recorded, offers no Tell them again", async () => {
  const { update } = mount();
  await act(async () => { update({ request: told }); });
  expect(screen.getByRole("status")).toHaveTextContent(LINE);
  expect(screen.queryByText(new RegExp(NOT_TOLD))).toBeNull();
  await act(async () => { update({ request: offered }); });
  expect(screen.queryByRole("button", { name: /Tell them in the app/ })).toBeNull();
});

test("a notice that still can't be sent says so, and the button stays to try again", async () => {
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: { code: "acknowledgement_notice_not_written",
    message: "They couldn't be told in the app just now. Nothing else changed. Try again." } } } });
  const { update } = mount();
  await act(async () => { update({ request: notTold }); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("They couldn't be told in the app just now. Nothing else changed. Try again.");
  expect(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })).toBeEnabled();
});

test("an answer given meanwhile reads the list again, which says where it stands", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "They've already responded to this acknowledgement, so there's nothing to tell them." } } } });
  const onOffered = jest.fn(() => Promise.resolve());
  render(<AcknowledgementOffer request={notTold} enabled onOffered={onOffered} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })); });
  expect(onOffered).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("alert")).toHaveTextContent("They've already responded");
});

test("while telling, the button says so and a second press sends nothing", async () => {
  let land;
  api.post.mockImplementation(() => new Promise(resolve => { land = resolve; }));
  render(<AcknowledgementOffer request={notTold} enabled onOffered={jest.fn(() => Promise.resolve())} />);
  fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" }));
  const busy = await screen.findByRole("button", { name: "Telling them in the app: Arena rules" });
  fireEvent.click(busy);
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { land({ data: {} }); });
});

test("a reload that doesn't bring \"told\" in never moves focus later, when another reload does", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { update } = mount();
  await act(async () => { update({ request: notTold }); });
  const button = screen.getByRole("button", { name: "Tell them in the app: Arena rules" });
  button.focus();
  await act(async () => { fireEvent.click(button); });
  document.activeElement.blur();
  await act(async () => { update({ request: told }); });
  expect(screen.getByText(LINE)).not.toHaveFocus();
});

test("someone who moved to another control while telling keeps it", async () => {
  let reload;
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  await act(async () => { update({ request: notTold }); });
  setOnOffered(() => new Promise(resolve => { reload = resolve; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })); });
  const refresh = screen.getByRole("button", { name: "Refresh" });
  refresh.focus();
  await act(async () => { update({ request: told }); reload(); });
  expect(refresh).toHaveFocus();
});

// Review 2: answered meanwhile, the reload takes the button away; focus goes to the line saying where it stands, and
// why nothing was sent stays on the page.
test("an answer given meanwhile moves focus to the line the reload brings, and says why nothing was sent", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "They've already responded to this acknowledgement, so there's nothing to tell them." } } } });
  const accepted = { ...base, acknowledgement: { state: "accepted", version: 2 } };
  const { update, setOnOffered } = mount();
  await act(async () => { update({ request: notTold }); });
  setOnOffered(() => { update({ request: accepted }); return Promise.resolve(); });
  const button = screen.getByRole("button", { name: "Tell them in the app: Arena rules" });
  button.focus();
  await act(async () => { fireEvent.click(button); });
  await waitFor(() => expect(screen.getByText("Accepted in the app (version 2). This isn't a legal signature.")).toHaveFocus());
  expect(screen.getByRole("alert")).toHaveTextContent("They've already responded");
});

test("an offer whose notice failed says so in the line focus moves to", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { update, setOnOffered } = mount();
  setOnOffered(() => { update({ request: notTold }); return Promise.resolve(); });
  const button = screen.getByRole("button", { name: "Offer in the app: Arena rules" });
  button.focus();
  await act(async () => { fireEvent.click(button); });
  const line = screen.getByRole("status");
  await waitFor(() => expect(line).toHaveFocus());
  expect(line).toHaveTextContent(NOT_TOLD);
});

// Review 3: an offer that failed here and then turns out to have been made says so, without the old failure beside it.
test("a failed offer's words go once the reload shows it was offered", async () => {
  api.post.mockRejectedValue(new Error("timeout"));
  const { update } = mount();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("It couldn't be offered. Try again.");
  await act(async () => { update({ request: told }); });
  expect(screen.getByRole("status")).toHaveTextContent(LINE);
  expect(screen.queryByRole("alert")).toBeNull();
});

// Review 4: a failure to tell them goes once a reload this card didn't start shows them told; only why nothing was
// sent (answered, or no longer offered) stays beside the line its own reload brings.
test("a failure to tell them goes once a later reload shows them told", async () => {
  api.post.mockRejectedValue(new Error("timeout"));
  const { update } = mount();
  await act(async () => { update({ request: notTold }); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("They couldn't be told. Try again.");
  await act(async () => { update({ request: told }); });
  expect(screen.queryByRole("alert")).toBeNull();
});

// The lead's review of #1962: a refusal the facility gate says in plain words (a read-only barn: core/tenancy
// READ_ONLY_DETAIL) reaches the manager as it is, never "Try again", which can't work; a 404 is not available now.
const READ_ONLY = "This barn is read-only until the subscription payment is made. Viewing and exporting records still work.";
const UNAVAILABLE = "This acknowledgement isn't available in the app now.";


test.each([[403, READ_ONLY, READ_ONLY], [404, "Not Found", UNAVAILABLE]])(
  "an offer refused %s is said in words that fit it, never to try again", async (status, detail, words) => {
    api.post.mockRejectedValue({ response: { status, data: { detail } } });
    mount();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Offer in the app: Arena rules" })); });
    expect(screen.getByRole("alert")).toHaveTextContent(words);
    expect(screen.queryByText(/Try again/)).toBeNull();
  });

test.each([[403, READ_ONLY, READ_ONLY], [404, "Not Found", UNAVAILABLE]])(
  "telling them again refused %s is said in words that fit it, never to try again", async (status, detail, words) => {
    api.post.mockRejectedValue({ response: { status, data: { detail } } });
    const { update } = mount();
    update({ request: notTold });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Tell them in the app: Arena rules" })); });
    expect(screen.getByRole("alert")).toHaveTextContent(words);
    expect(screen.queryByText(/Try again/)).toBeNull();
  });
