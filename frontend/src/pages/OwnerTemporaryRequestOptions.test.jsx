import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import OwnerTemporaryRequestHistory from "./OwnerTemporaryRequestHistory";

// FF-46-R005: what the owner's form offers comes from the server, and a lost or refused answer never traps the owner or
// costs them what they typed.
let mockUser;
let history;
let options;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const path = "/horses/fern/temporary-requests";
const dates = { start_date: "2026-12-20", end_date: "2026-12-23" };
const row = { id: "tmpr-1", horse_id: "fern", barn_id: "b1", requested_by: "o1", kind: "service", status: "pending",
  requested: "Hoof check", requested_dates: dates };
const reply = items => ({ data: { items } });
const offers = (over = {}) => ({ data: { horse_id: "fern", may_ask: true, why_not: null, max_documents: 2,
  providers: [{ id: "vet", name: "Dr Synthetic" }, { id: "farrier", name: "Synthetic Farrier" }],
  documents: [{ id: "d1", title: "Rehab plan" }, { id: "d2", title: "X-ray" }, { id: "d3", title: "Feed chart" }], ...over } });
const page = () => <OwnerTemporaryRequestHistory horses={[{ id: "fern", name: "Fern", owned: true }, { id: "rowan", name: "Rowan", owned: true }]} />;
const choose = id => fireEvent.change(screen.getByLabelText("Horse"), { target: { value: id } });
const open = () => { const view = render(page()); choose("fern"); return view; };
const form = () => screen.findByRole("form", { name: "Request a temporary service" });
const change = (region, label, value) => fireEvent.change(within(region).getByLabelText(label), { target: { value } });
function fill(region) {
  change(region, "Requested service", "Hoof check");
  change(region, "Start date", dates.start_date);
  change(region, "End date", dates.end_date);
  change(region, "Instructions (optional)", "Use the east aisle");
  change(region, "Afterward", "arrangement");
  change(region, "Arrangement afterward", "Back to turnout");
}
const provider = region => within(region).getByRole("combobox", { name: /^Provider \(optional\)/ });
const typed = { kind: "service", requested: "Hoof check", ...dates, instructions: "Use the east aisle",
  afterward: { mode: "arrangement", arrangement: "Back to turnout" } };
const sent = () => api.post.mock.calls.map(([, body]) => body);

beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: "o1", role: "horse_owner", barn_id: "b1" };   // no age on record
  activeBarn.set("b1");
  sessionIdentity.set(mockUser);
  history = jest.fn().mockResolvedValue(reply([]));
  options = jest.fn().mockResolvedValue(offers());
  api.get.mockImplementation((url, config) => (url.endsWith("/options") ? options(url, config) : history(url, config)));
  api.post.mockResolvedValue({ status: 201, data: row });
});
afterEach(() => { sessionIdentity.set(null); activeBarn.clear(); });

test("a service request names the chosen provider and attaches the chosen documents", async () => {
  open();
  const region = await form();
  expect(options.mock.calls).toEqual([[path + "/options", expect.objectContaining({ _expectedUser: "o1", _expectedBarn: "b1" })]]);
  fill(region);
  expect(within(provider(region)).getAllByRole("option").map(option => option.textContent))
    .toEqual(["No one in particular", "Dr Synthetic", "Synthetic Farrier"]);
  fireEvent.change(provider(region), { target: { value: "vet" } });
  fireEvent.click(within(region).getByRole("checkbox", { name: "Rehab plan" }));
  fireEvent.click(within(region).getByRole("checkbox", { name: "Feed chart" }));
  await act(async () => { fireEvent.submit(region); });
  expect(sent()).toEqual([{ ...typed, provider_user_id: "vet", document_ids: ["d1", "d3"] }]);
});

test("nothing is named or attached unless it is chosen, and a care change never names a provider", async () => {
  open();
  const region = await form();
  fireEvent.change(provider(region), { target: { value: "vet" } });
  change(region, "Request type", "care_change");
  const care = screen.getByRole("form", { name: "Request a temporary care change" });
  expect(within(care).queryByText(/provider/i)).toBeNull();
  change(care, "Requested care change", "Night turnout");
  change(care, "Start date", dates.start_date);
  change(care, "End date", dates.end_date);
  change(care, "Afterward", "staff_review");
  await act(async () => { fireEvent.submit(care); });
  expect(sent()).toEqual([{ kind: "care_change", requested: "Night turnout", ...dates, afterward: { mode: "staff_review" } }]);
});

test("more documents than the server takes are not sent", async () => {
  open();
  const region = await form();
  fill(region);
  for (const box of within(region).getAllByRole("checkbox")) fireEvent.click(box);
  fireEvent.submit(region);
  expect(within(region).getByRole("alert")).toHaveTextContent("Attach at most 2 documents.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(within(region).getByRole("checkbox", { name: "X-ray" }));
  await act(async () => { fireEvent.submit(region); });
  expect(sent()).toEqual([{ ...typed, document_ids: ["d1", "d3"] }]);
});

test("with no provider on the horse and no documents, the form says so and offers neither", async () => {
  options.mockResolvedValue(offers({ providers: [], documents: [] }));
  open();
  const region = await form();
  expect(region).toHaveTextContent("There's no provider a request for this horse can name now.");
  expect(within(region).queryByRole("checkbox")).toBeNull();
  expect(within(region).queryByText(/Documents to attach/)).toBeNull();
});

test("the provider menu is named once, and its note describes it", async () => {
  open();
  const menu = provider(await form());
  expect(menu).not.toHaveAccessibleName(/approved/);
  expect(menu).toHaveAccessibleDescription(/^If the request is approved, they can read it/);
});

test("a cut document list says so, and a whole one doesn't", async () => {
  options.mockResolvedValue(offers({ more_documents: true }));
  open();
  expect(await form()).toHaveTextContent("Older documents aren't listed here.");
  options.mockResolvedValue(offers({ horse_id: "rowan", more_documents: false }));
  choose("rowan");
  expect(await form()).not.toHaveTextContent("Older documents");
});

test.each([
  ["no age on record", "age_unknown", /can't confirm your age/],
  ["a minor", "minor", /someone under 18/],
  ["a reason this screen doesn't know", "something_new", /Request submission is unavailable/],
])("%s is told why there is no form, and still reads the history", async (_name, why_not, words) => {
  history.mockResolvedValue(reply([row]));
  options.mockResolvedValue(offers({ may_ask: false, why_not, providers: [], documents: [] }));
  open();
  expect(await screen.findByText(words)).toBeInTheDocument();
  expect(screen.getByText("Pending")).toBeInTheDocument();
  expect(screen.queryByRole("form")).toBeNull();
});

test("an owner with no age on record gets the form wherever the server would take their request", async () => {
  open();
  expect(await form()).toBeInTheDocument();
  expect(screen.queryByText(/confirm your age/)).toBeNull();
});

test.each([
  ["a failure", () => Promise.reject(new Error("offline"))],
  ["another horse's choices", () => Promise.resolve(offers({ horse_id: "rowan" }))],
  ["an answer with no yes or no", () => Promise.resolve(offers({ may_ask: undefined }))],
])("%s instead of the choices offers another try, not a form", async (_name, answer) => {
  options.mockImplementationOnce(answer);
  open();
  expect(await screen.findByText("The request form could not be loaded.")).toBeInTheDocument();
  expect(screen.queryByRole("form")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Load the form again" }));
  expect(await form()).toBeInTheDocument();
  expect(options).toHaveBeenCalledTimes(2);
});

test.each([[403, /submission is unavailable/], [404, /submission is unavailable/], [401, /Sign in again/]])(
  "a %s on the choices shows no form and no server words", async (status, words) => {
    options.mockRejectedValue({ response: { status, data: { detail: "Synthetic private reason" } } });
    open();
    expect((await screen.findAllByText(words)).length).toBeGreaterThan(0);
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.queryByText(/Synthetic private reason/)).toBeNull();
  });

test("choices that arrive after another horse is chosen are never shown for it", async () => {
  let late;
  options.mockImplementationOnce(() => new Promise(resolve => { late = resolve; }));
  options.mockResolvedValueOnce(offers({ horse_id: "rowan", providers: [{ id: "other", name: "Rowan's vet" }] }));
  open();
  await screen.findByText("Loading the request form…");
  choose("rowan");
  const region = await form();
  await act(async () => late(offers()));
  expect(within(provider(region)).getAllByRole("option").map(option => option.textContent)).toEqual(["No one in particular", "Rowan's vet"]);
});

describe("when the reply is lost", () => {
  async function lose() {
    api.post.mockRejectedValueOnce(new Error("Connection lost"));
    open();
    const region = await form();
    fill(region);
    fireEvent.change(provider(region), { target: { value: "farrier" } });
    fireEvent.click(within(region).getByRole("checkbox", { name: "X-ray" }));
    fireEvent.submit(region);
    await screen.findByText("We could not confirm whether the request was recorded.");
    expect(screen.queryByRole("button", { name: /in the list/ })).toBeNull();   // nothing to compare with yet
  }
  const refresh = () => act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refresh request history" })); });

  test("the owner compares the list and, if it isn't there, sends the same words again once", async () => {
    await lose();
    await refresh();
    expect(screen.getByText(/Look for it in the list above: Hoof check, 2026-12-20 to 2026-12-23\./)).toHaveTextContent("check when it was asked");
    fireEvent.click(screen.getByRole("button", { name: "It isn't in the list" }));
    expect(api.post).toHaveBeenCalledTimes(1);   // choosing sends nothing
    const again = await form();
    expect(within(again).getByRole("heading", { name: "Request a temporary service" })).toHaveFocus();
    expect(within(again).getByLabelText("Requested service")).toHaveValue("Hoof check");
    expect(provider(again)).toHaveValue("farrier");
    expect(within(again).getByRole("checkbox", { name: "X-ray" })).toBeChecked();
    expect(within(again).getByRole("checkbox", { name: "Rehab plan" })).not.toBeChecked();
    history.mockResolvedValue(reply([row]));
    await act(async () => { fireEvent.submit(again); });
    const full = { ...typed, provider_user_id: "farrier", document_ids: ["d2"] };
    expect(sent()).toEqual([full, full]);
    expect(await screen.findByText("Request confirmed in history.")).toBeInTheDocument();
  });

  test("if it is in the list, the next request starts blank", async () => {
    await lose();
    history.mockResolvedValue(reply([row]));
    await refresh();
    fireEvent.click(screen.getByRole("button", { name: "It's in the list" }));
    const next = await form();
    expect(within(next).getByRole("heading", { name: "Request a temporary service" })).toHaveFocus();
    expect(within(next).getByLabelText("Requested service")).toHaveValue("");
    expect(provider(next)).toHaveValue("");
    expect(within(next).getAllByRole("checkbox").some(box => box.checked)).toBe(false);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a list that couldn't be read again gives nothing to compare", async () => {
    await lose();
    history.mockRejectedValueOnce(new Error("offline"));
    await refresh();
    expect(screen.queryByRole("button", { name: /in the list/ })).toBeNull();
    await refresh();
    expect(screen.getByRole("button", { name: "It isn't in the list" })).toBeInTheDocument();
  });

  test("a request the server did record is never offered for sending again", async () => {
    open();
    const region = await form();
    fill(region);
    await act(async () => { fireEvent.submit(region); });   // 201, but the list that follows doesn't show it
    expect(screen.getByText("The submitted request could not be confirmed in history.")).toBeInTheDocument();
    await refresh();
    expect(screen.queryByRole("button", { name: /in the list/ })).toBeNull();
  });
});

describe("when the server won't take the request as sent", () => {
  const words = "That provider can't be named on a request for this horse now.";
  const gone = /Something you chose is no longer listed here/;

  test("its words are shown, the typing stays, and the choices are read again", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: words } } });
    open();
    const region = await form();
    fill(region);
    fireEvent.change(provider(region), { target: { value: "farrier" } });
    options.mockResolvedValue(offers({ providers: [{ id: "vet", name: "Dr Synthetic" }] }));
    await act(async () => { fireEvent.submit(region); });
    expect(within(region).getByRole("alert")).toHaveTextContent(words);
    expect(within(region).getByRole("button", { name: "Submit request" })).toHaveFocus();
    expect(provider(region)).toHaveValue("");
    expect(within(region).getByRole("status")).toHaveTextContent(gone);
    expect(within(region).getByLabelText("Requested service")).toHaveValue("Hoof check");
    expect(within(region).getByLabelText("Arrangement afterward")).toHaveValue("Back to turnout");
    expect(within(provider(region)).queryByRole("option", { name: "Synthetic Farrier" })).toBeNull();
    fireEvent.change(provider(region), { target: { value: "vet" } });
    await act(async () => { fireEvent.submit(region); });
    expect(sent()[1]).toEqual({ ...typed, provider_user_id: "vet" });
  });

  test("a chosen document that has gone is said to be gone, and one still there stays chosen", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "synthetic" } } });
    open();
    const region = await form();
    fill(region);
    fireEvent.click(within(region).getByRole("checkbox", { name: "Rehab plan" }));
    fireEvent.click(within(region).getByRole("checkbox", { name: "X-ray" }));
    options.mockResolvedValue(offers({ documents: [{ id: "d2", title: "X-ray" }] }));
    await act(async () => { fireEvent.submit(region); });
    expect(within(region).getByRole("status")).toHaveTextContent(gone);
    expect(within(region).getByRole("checkbox", { name: "X-ray" })).toBeChecked();
    await act(async () => { fireEvent.submit(region); });
    expect(sent()[1]).toEqual({ ...typed, document_ids: ["d2"] });
  });

  test("when the choices read again say no request may be made, the form goes", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: words } } });
    open();
    const region = await form();
    fill(region);
    options.mockRejectedValue({ response: { status: 403, data: { detail: "Synthetic private reason" } } });
    await act(async () => { fireEvent.submit(region); });
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.getByText("Request submission is unavailable.")).toBeInTheDocument();
    expect(screen.queryByText(/Synthetic private reason/)).toBeNull();
  });

  test("a failed re-read of the choices keeps the form and its text", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: words } } });
    open();
    const region = await form();
    fill(region);
    fireEvent.change(provider(region), { target: { value: "vet" } });
    options.mockRejectedValue(new Error("offline"));
    await act(async () => { fireEvent.submit(region); });
    expect(screen.getByRole("form")).toBe(region);   // still on the page: a removed form would keep its text too
    expect(within(region).getByLabelText("Requested service")).toHaveValue("Hoof check");
    expect(provider(region)).toHaveValue("vet");
    expect(within(region).queryByText(gone)).toBeNull();
  });

  test("someone who has moved on by the time it is refused stays where they are", async () => {
    let refuse;
    api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
    open();
    const region = await form();
    fill(region);
    fireEvent.submit(region);
    const horse = screen.getByLabelText("Horse");
    act(() => horse.focus());
    await act(async () => refuse({ response: { status: 422, data: { detail: words } } }));
    expect(within(region).getByRole("alert")).toHaveTextContent(words);
    expect(horse).toHaveFocus();
  });

  test("an answer without words gets the form's own", async () => {
    api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: [{ loc: ["body"], msg: "synthetic" }] } } });
    open();
    const region = await form();
    fill(region);
    await act(async () => { fireEvent.submit(region); });
    expect(within(region).getByRole("alert")).toHaveTextContent("Check the request description, dates and afterward choice.");
  });
});
