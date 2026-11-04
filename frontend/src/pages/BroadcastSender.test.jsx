import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: v => String(v || "") }));
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../lib/api";
import BroadcastSender from "./BroadcastSender";
import { BroadcastsLink } from "./Broadcasts";
// What the real routes returned: backend/tests/test_broadcast_screen_contract.py keeps this file true.
import routes from "./__fixtures__/broadcast_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const open = () => render(<MemoryRouter><BroadcastSender /></MemoryRouter>);
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = name => fireEvent.click(screen.getByRole("button", { name }));
const SEND = "Send broadcast";

function wire(overrides = {}) {
  const table = {
    "/broadcasts/sent": routes.sent_list,
    "/broadcasts/people": routes.people,
    "/broadcast-audiences": { audiences: [] },
    "/broadcast-threads": routes.threads,
    ...overrides,
  };
  api.get.mockImplementation(url => {
    if (!(url in table)) return Promise.reject({ response: { status: 404 } });
    const answer = typeof table[url] === "function" ? table[url]() : table[url];
    return answer?.response ? Promise.reject(answer) : Promise.resolve({ data: clone(answer) });
  });
}
const posts = table => api.post.mockImplementation((url, body) => {
  const answer = typeof table[url] === "function" ? table[url](body) : table[url];
  if (answer === undefined) return Promise.reject({ response: { status: 404 } });
  return answer?.response ? Promise.reject(answer) : Promise.resolve({ data: clone(answer) });
});
const reviewed = async () => {
  open();
  await screen.findByRole("button", { name: "Review audience" });
  await act(async () => { click("Review audience"); });
  await screen.findByTestId("broadcast-review");
};

beforeEach(() => {
  jest.resetAllMocks();
  mockUser = { id: "mgr", role: "barn_manager" };
});

test("a manager reviews who a send reaches before they can send it", async () => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review, "/broadcasts": routes.sent_one });
  open();
  await screen.findByRole("button", { name: "Review audience" });
  type("Subject", "Arena closed");
  type("Message", "Footing work.");
  expect(screen.getByRole("button", { name: SEND })).toBeDisabled();
  await act(async () => { click("Review audience"); });
  expect(api.post).toHaveBeenCalledWith("/broadcasts/audience-review", { criteria: { kind: "facility_clients" } });
  const panel = await screen.findByTestId("broadcast-review");
  expect(panel).toHaveTextContent("5 people will receive this");
  expect(within(screen.getByTestId("broadcast-review-recipients")).getByText("Teen-1")).toBeInTheDocument();
  expect(panel).toHaveTextContent("1 minor does not receive this directly");
  expect(panel).toHaveTextContent("Email and text are not sent yet");
  expect(panel).toHaveTextContent("Recipients do not see each other");
  await act(async () => { click(SEND); });
  expect(api.post).toHaveBeenLastCalledWith("/broadcasts", expect.objectContaining({
    subject: "Arena closed", body: "Footing work.", criteria: { kind: "facility_clients" }, review_token: routes.review.review_token,
  }));
  expect(await screen.findByRole("status")).toHaveTextContent("Your broadcast was sent to 5 people.");
  expect(screen.getByLabelText("Subject")).toHaveValue("");
  expect(screen.getByRole("button", { name: SEND })).toBeDisabled();
});

test("a trainer's audience is their program, and the page never offers every client", async () => {
  mockUser = { id: "trainer-1", role: "trainer" };
  wire({ "/broadcasts/people": { ...routes.people, scope: "program" } });
  posts({ "/broadcasts/audience-review": routes.review });
  open();
  await screen.findByRole("button", { name: "Review audience" });
  expect(screen.getByLabelText("Every client in your training program")).toBeChecked();
  expect(screen.queryByText("Every client of the barn")).toBeNull();
  await act(async () => { click("Review audience"); });
  expect(api.post).toHaveBeenCalledWith("/broadcasts/audience-review", { criteria: { kind: "program_clients" } });
});

test("changing who it goes to drops the review, so the old list can't be sent", async () => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review });
  await reviewed();
  type("Subject", "S");
  type("Message", "B");
  expect(screen.getByRole("button", { name: SEND })).toBeEnabled();
  fireEvent.click(screen.getByLabelText("People you choose"));
  expect(screen.queryByTestId("broadcast-review")).toBeNull();
  expect(screen.getByRole("button", { name: SEND })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Review audience" })).toBeDisabled();
});

test("a named audience comes from the sender's own clients, and anyone out of reach is shown as left out", async () => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review_someone_out_of_reach });
  open();
  await screen.findByRole("button", { name: "Review audience" });
  fireEvent.click(screen.getByLabelText("People you choose"));
  type("Find a person", "owner-1");
  expect(within(screen.getByTestId("broadcast-people")).queryByText("Teen-1")).toBeNull();
  fireEvent.click(screen.getByLabelText("Owner-1"));
  await act(async () => { click("Review audience"); });
  expect(api.post).toHaveBeenCalledWith("/broadcasts/audience-review", { criteria: { kind: "named", user_ids: ["owner-1"] } });
  expect(await screen.findByTestId("broadcast-review")).toHaveTextContent("Left out, because you cannot reach them: Someone no longer listed");
});

test("if the audience changed, nothing is resent on its own: the new list is shown and the same id retries", async () => {
  wire();
  const fresh = { ...routes.send_stale.detail.review, count: 9, review_token: "f".repeat(64) };
  let tries = 0;
  posts({
    "/broadcasts/audience-review": routes.review,
    "/broadcasts": () => { tries += 1; return tries === 1 ? refused(409, { ...routes.send_stale.detail, review: fresh }) : routes.sent_one; },
  });
  await reviewed();
  type("Subject", "S");
  type("Message", "B");
  await act(async () => { click(SEND); });
  expect(await screen.findByRole("status")).toHaveTextContent("The audience changed. Review it again.");
  expect(screen.getByTestId("broadcast-review")).toHaveTextContent("9 people will receive this");
  expect(api.post.mock.calls.filter(([url]) => url === "/broadcasts")).toHaveLength(1);
  await act(async () => { click(SEND); });
  const sends = api.post.mock.calls.filter(([url]) => url === "/broadcasts").map(([, body]) => body);
  expect(sends[1].review_token).toBe(fresh.review_token);
  expect(sends[1].request_id).toBe(sends[0].request_id);
});

test("each set of words keeps its own request id, even after other words were tried in between", async () => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review, "/broadcasts": refused(422, "Refused.") });
  await reviewed();
  type("Subject", "S");
  type("Message", "B");
  await act(async () => { click(SEND); });
  await act(async () => { click(SEND); });
  type("Message", "Different words");
  await act(async () => { click(SEND); });
  type("Message", "B");
  await act(async () => { click(SEND); });
  const ids = api.post.mock.calls.filter(([url]) => url === "/broadcasts").map(([, body]) => body.request_id);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).not.toBe(ids[0]);
  expect(ids[3]).toBe(ids[0]);
});

test.each([["no answer at all", { message: "Network Error" }], ["a server fault", refused(500)]])("%s is never reported as not sent", async (_, failure) => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review });
  await reviewed();
  api.post.mockRejectedValueOnce(failure);
  type("Subject", "S");
  type("Message", "B");
  const sentReads = api.get.mock.calls.filter(([url]) => url === "/broadcasts/sent").length;
  await act(async () => { click(SEND); });
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("We could not confirm this went out");
  expect(alert).not.toHaveTextContent("not sent");
  expect(api.get.mock.calls.filter(([url]) => url === "/broadcasts/sent").length).toBe(sentReads + 1);
  expect(screen.getByLabelText("Subject")).toHaveValue("S");
});

test.each([
  [{ delivery_state: "delivered", dropped_count: 0, recipient_count: 5 }, "Your broadcast was sent to 5 people."],
  [{ delivery_state: "abandoned", dropped_count: 4, delivered_count: 1, recipient_count: 5 }, "Your broadcast reached 1 of 5 people."],
  [{ delivery_state: "delivering", recipient_count: 5 }, "Your broadcast is still being delivered."],
])("the page reports what the send returned: %j", async (answer, words) => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review, "/broadcasts": { ...routes.sent_one, ...answer } });
  await reviewed();
  type("Subject", "S");
  type("Message", "B");
  await act(async () => { click(SEND); });
  expect(await screen.findByRole("status")).toHaveTextContent(words);
});

test("the minor notes stay true when a guardian stands in for a child who doesn't receive it", async () => {
  wire();
  posts({ "/broadcasts/audience-review": { ...routes.review, minor_rule: { held: 1, guardian_copies: 1 }, held_by_guardian_restriction: 2 } });
  await reviewed();
  const notes = screen.getByTestId("broadcast-review-notes");
  expect(notes).toHaveTextContent("1 guardian added because of minors in this audience.");
  expect(notes).not.toHaveTextContent("receives it too");
  expect(notes).toHaveTextContent("2 minors are left out because a guardian asked for contact to stop.");
});

test("a refusal shows the backend's words, never a detail's ids", async () => {
  wire();
  posts({ "/broadcasts/audience-review": refused(422, { code: "audience_too_large", message: "This audience is too large to review.", ids: ["secret-id"] }) });
  open();
  await screen.findByRole("button", { name: "Review audience" });
  await act(async () => { click("Review audience"); });
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("This audience is too large to review.");
  expect(alert).not.toHaveTextContent("secret-id");
});

test("a reviewed audience can be saved", async () => {
  wire();
  posts({ "/broadcasts/audience-review": routes.review, "/broadcast-audiences": routes.saved });
  await reviewed();
  type("Save this audience (optional)", "Two owners");
  await act(async () => { click("Save audience"); });
  expect(api.post).toHaveBeenLastCalledWith("/broadcast-audiences", { name: "Two owners", criteria: { kind: "facility_clients" }, review_token: routes.review.review_token });
  expect(await screen.findByRole("status")).toHaveTextContent("Saved as Two owners.");
});

test("a saved audience that changed must be accepted before it can be sent, and shows who changed", async () => {
  const id = routes.saved.id;
  const accepted = { ...routes.saved_review, added_user_ids: [], removed_user_ids: [], review_required: false };
  let review = routes.saved_review;
  wire({ "/broadcast-audiences": routes.saved_list, [`/broadcast-audiences/${id}/review`]: () => review });
  posts({ [`/broadcast-audiences/${id}/confirm-review`]: () => { review = accepted; return routes.saved_confirm; } });
  open();
  fireEvent.click(await screen.findByLabelText("A saved audience"));
  await act(async () => { click("Review audience"); });
  expect(await screen.findByTestId("broadcast-review")).toHaveTextContent("Added since your last review: Owner-2");
  type("Subject", "S");
  type("Message", "B");
  expect(screen.getByRole("button", { name: SEND })).toBeDisabled();
  await act(async () => { click("Accept this audience"); });
  expect(api.post).toHaveBeenCalledWith(`/broadcast-audiences/${id}/confirm-review`, { review_token: routes.saved_review.review_token });
  await waitFor(() => expect(screen.getByRole("button", { name: SEND })).toBeEnabled());
  expect(screen.getByTestId("broadcast-review")).not.toHaveTextContent("Added since");
});

test("an accepted audience says so even if the next read fails, and never claims it wasn't accepted", async () => {
  const id = routes.saved.id;
  let reads = 0;
  wire({ "/broadcast-audiences": routes.saved_list, [`/broadcast-audiences/${id}/review`]: () => { reads += 1; return reads === 1 ? routes.saved_review : refused(500); } });
  posts({ [`/broadcast-audiences/${id}/confirm-review`]: routes.saved_confirm });
  open();
  fireEvent.click(await screen.findByLabelText("A saved audience"));
  await act(async () => { click("Review audience"); });
  await act(async () => { click("Accept this audience"); });
  expect(await screen.findByRole("status")).toHaveTextContent("Accepted. Review the audience again to send.");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("button", { name: SEND })).toBeDisabled();
});

test("the audience can't be changed while a review is on its way, and a send names what was reviewed", async () => {
  wire();
  let answer;
  posts({ "/broadcasts/audience-review": () => undefined });
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  open();
  await screen.findByRole("button", { name: "Review audience" });
  click("Review audience");
  expect(screen.getByLabelText("People you choose")).toBeDisabled();
  posts({ "/broadcasts": routes.sent_one });
  await act(async () => { answer({ data: clone(routes.review_someone_out_of_reach) }); });
  type("Subject", "S");
  type("Message", "B");
  await act(async () => { click(SEND); });
  expect(api.post).toHaveBeenLastCalledWith("/broadcasts", expect.objectContaining({ criteria: routes.review_someone_out_of_reach.criteria }));
});

test("a sent list that won't refresh after a send doesn't take the page away", async () => {
  let reads = 0;
  wire({ "/broadcasts/sent": () => { reads += 1; return reads === 1 ? routes.sent_list : refused(500); } });
  posts({ "/broadcasts/audience-review": routes.review, "/broadcasts": routes.sent_one });
  await reviewed();
  type("Subject", "S");
  type("Message", "B");
  await act(async () => { click(SEND); });
  expect(await screen.findByRole("alert")).toHaveTextContent("This list could not be refreshed");
  expect(screen.getByRole("status")).toHaveTextContent("Your broadcast was sent to 5 people.");
  expect(screen.getByRole("button", { name: "Review audience" })).toBeInTheDocument();
});

test("a saved audience can be removed, after asking", async () => {
  const id = routes.saved.id;
  wire({ "/broadcast-audiences": routes.saved_list });
  posts({ [`/broadcast-audiences/${id}/archive`]: routes.saved_archive });
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(false);
  open();
  fireEvent.click(await screen.findByLabelText("A saved audience"));
  click("Remove this saved audience");
  expect(api.post).not.toHaveBeenCalled();
  confirm.mockReturnValue(true);
  await act(async () => { click("Remove this saved audience"); });
  expect(api.post).toHaveBeenCalledWith(`/broadcast-audiences/${id}/archive`);
  confirm.mockRestore();
});

test("the sent list shows delivery and reads, and opens the private replies", async () => {
  wire();
  open();
  const list = await screen.findByTestId("broadcasts-sent");
  expect(list).toHaveTextContent("Delivered to 5 of 5");
  expect(list).toHaveTextContent("Read by 0");
  expect(list).toHaveTextContent("1 reply");
  await act(async () => { click("Arena closed Saturday"); });
  expect(api.get).toHaveBeenCalledWith("/broadcast-threads", { params: { broadcast_id: routes.sent_one.id } });
  const link = await within(await screen.findByTestId("broadcast-sent-threads")).findByRole("link");
  expect(link).toHaveAttribute("href", `/broadcast-threads/${routes.threads.threads[0].id}`);
  expect(link).toHaveTextContent("Owner-1");
});

test("a broken reply load clears once it works again", async () => {
  let reads = 0;
  wire({ "/broadcast-threads": () => { reads += 1; return reads === 1 ? refused(500) : routes.threads; } });
  open();
  await screen.findByTestId("broadcasts-sent");
  await act(async () => { click("Arena closed Saturday"); });
  expect(await screen.findByRole("alert")).toHaveTextContent("Replies could not be loaded");
  await act(async () => { click("Arena closed Saturday"); });
  await act(async () => { click("Arena closed Saturday"); });
  expect(await screen.findByTestId("broadcast-sent-threads")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a change whose reason happens to be the word sender still shows in the history", async () => {
  const [row] = routes.sent_list.broadcasts;
  const history = [row.handler_history[0], { ...row.handler_history[1], reason: "sender" }];
  wire({ "/broadcasts/sent": { broadcasts: [{ ...row, handler_history: history }] } });
  open();
  await screen.findByTestId("broadcasts-sent");
  await act(async () => { click("Arena closed Saturday"); });
  const log = await screen.findByTestId("broadcast-handler-history");
  expect(log.querySelectorAll("li")).toHaveLength(1);
  expect(log).toHaveTextContent("Mgr added Trainer-1");
});

test("someone else's broadcast names its sender, and a departed handler isn't called unnamed", async () => {
  mockUser = { id: "other-manager", role: "barn_manager" };
  const [row] = routes.sent_list.broadcasts;
  wire({ "/broadcasts/sent": { broadcasts: [{ ...row, handler_user_ids: ["mgr", "gone-1"] }] } });
  open();
  expect(await screen.findByTestId("broadcasts-sent")).toHaveTextContent("From Mgr");
  expect(screen.getByText("Sent or handled by you")).toBeInTheDocument();
  await act(async () => { click("Arena closed Saturday"); });
  expect(await screen.findByTestId("broadcast-handlers")).toHaveTextContent("Someone no longer listed");
});

test("a broadcast still being delivered doesn't claim a count", async () => {
  const [row] = routes.sent_list.broadcasts;
  wire({ "/broadcasts/sent": { broadcasts: [{ ...row, delivery_state: "delivering", delivered_count: undefined }] } });
  open();
  expect(await screen.findByTestId("broadcasts-sent")).toHaveTextContent("Still being delivered");
});

test("handlers change only with a reason, and the page shows who changed them and why", async () => {
  wire();
  const updated = { ...routes.handler_added, handler_user_ids: ["mgr"], handler_history: [] };
  posts({ [`/broadcasts/${routes.sent_one.id}/handlers`]: updated });
  open();
  await screen.findByTestId("broadcasts-sent");
  await act(async () => { click("Arena closed Saturday"); });
  const box = await screen.findByTestId("broadcast-handlers");
  expect(screen.getByTestId("broadcast-handler-history")).toHaveTextContent("Mgr added Trainer-1");
  expect(screen.getByTestId("broadcast-handler-history")).toHaveTextContent("Covers the arena.");
  const remove = within(box).getAllByRole("button", { name: "Remove" });
  expect(remove[1]).toBeDisabled();
  fireEvent.change(within(box).getByLabelText("Reason for the change"), { target: { value: "Back from leave" } });
  await act(async () => { fireEvent.click(remove[1]); });
  expect(api.post).toHaveBeenCalledWith(`/broadcasts/${routes.sent_one.id}/handlers`, { user_id: "trainer-1", action: "remove", reason: "Back from leave" });
  await waitFor(() => expect(within(box).queryByRole("button", { name: "Remove" })).toBeNull());
  expect(screen.getByTestId("broadcasts-sent")).toHaveTextContent("Read by 0");
});

test("a handler who isn't management or the sender can read but not change handlers, and has no composer", async () => {
  mockUser = { id: "groom-1", role: "groom" };
  wire();
  open();
  await screen.findByTestId("broadcasts-sent");
  expect(screen.getByText("Broadcasts you handle")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review audience" })).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/broadcasts/people");
  await act(async () => { click("Arena closed Saturday"); });
  const box = await screen.findByTestId("broadcast-handlers");
  expect(box).toHaveTextContent("2 people handle replies to this.");
  expect(box).not.toHaveTextContent("Name not recorded");
  expect(within(box).queryByLabelText("Reason for the change")).toBeNull();
});

test("a trainer handling someone else's broadcast sees who handles it but can't change that", async () => {
  mockUser = { id: "trainer-1", role: "trainer" };
  wire({ "/broadcasts/people": { ...routes.people, scope: "program" } });
  open();
  await screen.findByTestId("broadcasts-sent");
  await act(async () => { click("Arena closed Saturday"); });
  const box = await screen.findByTestId("broadcast-handlers");
  expect(box).toHaveTextContent("Mgr");
  expect(box).toHaveTextContent("Trainer-1");
  expect(within(box).queryByLabelText("Reason for the change")).toBeNull();
  expect(within(box).queryByRole("button", { name: "Remove" })).toBeNull();
});

test("with the switch off the page says so and offers nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("This broadcast is not available.");
  expect(screen.queryByRole("button", { name: "Review audience" })).toBeNull();
});

test("the Messages link shows only when the routes answer", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const off = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  await act(async () => {});
  expect(off.container).toBeEmptyDOMElement();
  off.unmount();

  wire({ "/broadcasts/received": { broadcasts: [] }, "/broadcasts/sent": { broadcasts: [] } });
  render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Send a broadcast" })).toHaveAttribute("href", "/broadcasts");
});

test("staff who don't send see a link only once they handle something; clients never ask", async () => {
  mockUser = { id: "groom-1", role: "groom" };
  wire({ "/broadcasts/received": { broadcasts: [] }, "/broadcasts/sent": { broadcasts: [] } });
  const none = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  await act(async () => {});
  expect(none.container).toBeEmptyDOMElement();
  none.unmount();

  wire({ "/broadcasts/received": { broadcasts: [] } });
  render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Broadcasts you handle" })).toBeInTheDocument();

  api.get.mockClear();
  mockUser = { id: "owner-1", role: "horse_owner" };
  wire({ "/broadcasts/received": { broadcasts: [] } });
  render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  await act(async () => {});
  expect(api.get).not.toHaveBeenCalledWith("/broadcasts/sent");
});
