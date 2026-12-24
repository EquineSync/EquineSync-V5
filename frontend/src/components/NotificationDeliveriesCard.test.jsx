// FF-29-R004 / FF-29-R011 (B30): barn management sees what each channel did with its barn's task notices.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import NotificationDeliveriesCard from "./NotificationDeliveriesCard";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => mockUser?.barn_id } }));

const ROUTE = "/notifications/deliveries";
const err = (status) => Object.assign(new Error("x"), { response: status ? { status } : undefined });
const event = (id, over = {}) => ({
  id, event_type: "task.completed", category: "feed", title: "Feed task for Comet", occurred_at: "2026-12-09T08:50:00Z",
  recipient_count: 3, dispatch: { state: "done", at: "2026-12-09T08:50:30Z" }, in_app: { created: 0, read: 0 },
  email: { states: {}, held: {}, not_sent: {} }, ...over,
});
const answer = (events, over = {}) => ({ data: { events, more: false, limit: 25, guardian_manager: true, ...over } });
const mixed = event("ev-mixed", {
  in_app: { created: 3, read: 2, guardian_copies: 0, held: 0 },
  email: { states: { accepted: 1, failed: 1, outcome_unknown: 1 }, held: {}, not_sent: {} },
});
const NOT_AGAIN = "Not tried again automatically. If it matters, tell them another way.";
const NEXT_PASS = "Tried again by a later pass of the event, if they still get this email.";

beforeEach(() => {
  mockUser = { id: "manager-1", role: "barn_manager", barn_id: "barn-1" };
  api.get.mockReset();
});

const show = async () => {
  let view;
  await act(async () => { view = render(<NotificationDeliveriesCard className="mt-6" />); });
  return view;
};

test.each([[404], [403]])("a %i shows nothing: the switch is off or the reader isn't barn management", async (status) => {
  api.get.mockRejectedValue(err(status));
  const { container } = await show();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls[0][0]).toBe(ROUTE);
  expect(api.get.mock.calls[0][1].params).toEqual({ limit: 25 });
});

test.each([["a 500", err(500)], ["no answer", err()]])("a first read that fails (%s) shows nothing: it says nothing about the switch", async (_, failure) => {
  api.get.mockRejectedValue(failure);
  const { container } = await show();
  expect(container).toBeEmptyDOMElement();
});

test("a success on one channel beside a failure on another shows both, each in words, with no one named", async () => {
  api.get.mockResolvedValue(answer([mixed]));
  await show();
  const row = screen.getByTestId("delivery-event-ev-mixed");
  expect(row).toHaveTextContent("Feed task for Comet · Done");
  expect(within(row).getByTestId("delivery-app-ev-mixed")).toHaveTextContent("In the app: 3 notices created, 2 read");
  expect(within(row).getByTestId("delivery-ev-mixed-accepted")).toHaveTextContent("Accepted by the email service1 person");
  expect(within(row).getByTestId("delivery-ev-mixed-failed")).toHaveTextContent("Not sent: the email service refused it or an error stopped it1 person");
  // The event is done, so nothing tries it again.
  expect(within(row).getByTestId("delivery-ev-mixed-failed-step")).toHaveTextContent(NOT_AGAIN);
  expect(within(row).getByTestId("delivery-ev-mixed-outcome_unknown")).toHaveTextContent("Outcome not known1 person");
  expect(within(row).getByTestId("delivery-ev-mixed-outcome_unknown-step")).toHaveTextContent(
    "Not sent again automatically. Check with the person before sending it again.");
  // A finished dispatch adds no label of its own.
  expect(within(row).queryByTestId("delivery-dispatch-ev-mixed")).toBeNull();
});

test("never says delivered, and offers no resend or drain: only Refresh", async () => {
  api.get.mockResolvedValue(answer([mixed, event("ev-2", { email: { states: { accepted: 4 }, held: {}, not_sent: {} } })]));
  await show();
  const card = screen.getByTestId("notification-deliveries-card");
  expect(card.textContent).not.toMatch(/deliver/i);
  expect(card).toHaveTextContent("Accepted means the email service took the email; nothing records that it reached an inbox.");
  // FF-40-R007: consent is the person's own settings, read on each pass; a minor's guardians get it by the minor
  // rules (core/minor_communication.resolve_delivery_recipients), whatever their own settings say.
  expect(card).toHaveTextContent(
    "Email goes only to the people this notice is for whose notification settings include it, read again on every pass, and to a minor's guardians where the rules for minors send it to them. Others aren't counted under email, unless an earlier pass of this notice already recorded their email.");
  expect(within(card).getAllByRole("button").map((b) => b.textContent)).toEqual(["Refresh"]);
});

test.each([
  [true, "Add or verify the minor's guardian."],
  [false, "A barn manager can add or verify the minor's guardian."],
])("a minor with no guardian route is held, with the next step for who reads it (guardian manager: %p)", async (manager, step) => {
  api.get.mockResolvedValue(answer([event("ev-held", {
    email: { states: { held: 2 }, held: { held_guardian_undeliverable: 1, held_minor_rule: 1 }, not_sent: {} },
  })], { guardian_manager: manager }));
  await show();
  expect(screen.getByTestId("delivery-ev-held-held-held_guardian_undeliverable")).toHaveTextContent("Held: no verified guardian can receive this1 person");
  expect(screen.getByTestId("delivery-ev-held-held-held_guardian_undeliverable-step")).toHaveTextContent(step);
  expect(screen.getByTestId("delivery-ev-held-held-held_minor_rule")).toHaveTextContent("Not sent to the minor (under 13 or age not known)");
  expect(screen.getByTestId("delivery-ev-held-held-held_minor_rule-step")).toHaveTextContent(
    "Copies for their guardians are counted with the other outcomes here.");
  // The held total is listed by why, never as a bare count beside them.
  expect(screen.queryByTestId("delivery-ev-held-other-held")).toBeNull();
});

test.each([
  ["held_no_address", "Not sent: no email address on the account"],
  ["held_duplicate_address", "Not sent twice: someone else gets email at the same address"],
  ["held_switched_off", "Not sent: they turned this email off"],
  ["guardian_contact_restriction", "Not sent: a guardian contact restriction applies"],
  ["something_new", "Not sent: held"],
])("each held reason in words: %s", async (reason, words) => {
  api.get.mockResolvedValue(answer([event("ev", { email: { states: { held: 2 }, held: { [reason]: 2 }, not_sent: {} } })]));
  await show();
  expect(screen.getByTestId(`delivery-ev-held-${reason}`)).toHaveTextContent(`${words}2 people`);
});

test.each([
  ["dispatch_failed", "Not sent: it was waiting for quiet hours when the tries stopped", NOT_AGAIN],
  ["no_longer_a_recipient", "Not sent: by a later pass of the event, they no longer got this email", null],
  ["something_new", "Not sent", null],
])("each reason an email was not sent, in words: %s", async (reason, words, step) => {
  api.get.mockResolvedValue(answer([event("ev", { email: { states: { not_sent: 1 }, held: {}, not_sent: { [reason]: 1 } } })]));
  await show();
  expect(screen.getByTestId(`delivery-ev-not-sent-${reason}`)).toHaveTextContent(`${words}1 person`);
  if (step) expect(screen.getByTestId(`delivery-ev-not-sent-${reason}-step`)).toHaveTextContent(step);
  else expect(screen.queryByTestId(`delivery-ev-not-sent-${reason}-step`)).toBeNull();
  expect(screen.queryByTestId("delivery-ev-other-not_sent")).toBeNull();
});

// Each with a dispatch state the server returns it beside: "sending" only while a pass holds an unfinished event.
const RETRYING = { state: "retrying", attempts: 1, max_attempts: 3 };
test.each([
  ["sending", "Being sent", RETRYING],
  ["deferred", "Waiting for quiet hours", { state: "waiting_quiet_hours", until: "2026-12-09T13:00:00Z" }],
  ["not_configured", "Not sent: email sending wasn't available when this was handled", RETRYING],
  ["a_new_state", "Another outcome", RETRYING],
])("each email state in words: %s", async (state, words, dispatch) => {
  api.get.mockResolvedValue(answer([event("ev", { dispatch, email: { states: { [state]: 1 }, held: {}, not_sent: {} } })]));
  await show();
  expect(screen.getByTestId("delivery-email-ev")).toHaveTextContent(`${words}1 person`);
});

test.each([
  [{ state: "stopped", attempts: 3, max_attempts: 3, at: "2026-12-09T08:50:00Z" }, "Stopped",
    "3 tries ended in an error. Nothing more is tried automatically. If it matters, tell them another way."],
  [{ state: "retrying", attempts: 1, max_attempts: 3 }, "Trying again", "1 of 3 tries ended in an error. The next pass tries again."],
  [{ state: "waiting_quiet_hours", until: "2026-12-09T13:00:00Z" }, "Waiting for quiet hours", "Email waits for quiet hours to end, at "],
  [{ state: "waiting" }, "Not sent yet", "Waiting for the next pass."],
])("each dispatch state in words: %o", async (dispatch, label, words) => {
  api.get.mockResolvedValue(answer([event("ev", { dispatch })]));
  await show();
  const line = screen.getByTestId("delivery-dispatch-ev");
  expect(line).toHaveTextContent(label);
  expect(line).toHaveTextContent(words);
});

test.each([
  ["failed", { state: "done", at: "2026-12-09T08:50:30Z" }, NOT_AGAIN],
  ["failed", { state: "stopped", attempts: 3, max_attempts: 3, at: "2026-12-09T08:50:30Z" }, NOT_AGAIN],
  ["failed", { state: "retrying", attempts: 1, max_attempts: 3 }, NEXT_PASS],
  ["failed", { state: "waiting" }, NEXT_PASS],
  ["not_configured", { state: "done", at: "2026-12-09T08:50:30Z" }, NOT_AGAIN],
  ["not_configured", { state: "retrying", attempts: 1, max_attempts: 3 }, NEXT_PASS],
])("a %s email's next step depends on whether the event is finished (%o)", async (state, dispatch, step) => {
  api.get.mockResolvedValue(answer([event("ev", { dispatch, email: { states: { [state]: 1 }, held: {}, not_sent: {} } })]));
  await show();
  expect(screen.getByTestId(`delivery-ev-${state}-step`)).toHaveTextContent(step);
});

test.each([
  [true, "Add or verify the minor's guardian."],
  [false, "A barn manager can add or verify the minor's guardian."],
])("a minor's in-app notice no guardian could receive is held, with the step (guardian manager: %p)", async (manager, step) => {
  api.get.mockResolvedValue(answer([event("ev", { in_app: { created: 2, read: 1, guardian_copies: 1, held: 1 } })],
    { guardian_manager: manager }));
  await show();
  expect(screen.getByTestId("delivery-app-ev")).toHaveTextContent("In the app: 2 notices created (1 of them guardians' copies), 1 read");
  expect(screen.getByTestId("delivery-ev-app-held")).toHaveTextContent("Held in the app: no verified guardian can receive this1 person");
  expect(screen.getByTestId("delivery-ev-app-held-step")).toHaveTextContent(step);
});

test("no in-app hold and no guardians' copies add no words", async () => {
  api.get.mockResolvedValue(answer([mixed]));
  await show();
  expect(screen.getByTestId("delivery-app-ev-mixed").textContent).not.toMatch(/guardian/);
  expect(screen.queryByTestId("delivery-ev-mixed-app-held")).toBeNull();
});

test("an event with no email says so, and an empty barn says it has no task notices yet", async () => {
  api.get.mockResolvedValueOnce(answer([event("ev")]));
  await show();
  expect(screen.getByTestId("delivery-email-none-ev")).toHaveTextContent("No email recorded for this notice.");
  expect(screen.getByTestId("delivery-app-ev")).toHaveTextContent("In the app: no notice created");
  api.get.mockResolvedValueOnce(answer([]));
  await act(async () => { fireEvent.click(screen.getByTestId("notification-deliveries-refresh")); });
  expect(screen.getByTestId("notification-deliveries-empty")).toHaveTextContent("No task notices yet.");
});

test("a refresh that fails keeps what was shown and says it may be out of date; a refresh refused hides it", async () => {
  api.get.mockResolvedValueOnce(answer([mixed]));
  await show();
  api.get.mockRejectedValueOnce(err(500));
  await act(async () => { fireEvent.click(screen.getByTestId("notification-deliveries-refresh")); });
  expect(screen.getByTestId("notification-deliveries-stale")).toHaveTextContent("This couldn't be refreshed, so it may be out of date.");
  expect(screen.getByTestId("delivery-event-ev-mixed")).toBeInTheDocument();
  api.get.mockResolvedValueOnce(answer([mixed]));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(screen.queryByTestId("notification-deliveries-stale")).toBeNull();
  // The switch turned off since: the card goes.
  api.get.mockRejectedValueOnce(err(404));
  await act(async () => { fireEvent.click(screen.getByTestId("notification-deliveries-refresh")); });
  expect(screen.queryByTestId("notification-deliveries-card")).toBeNull();
});

test("older notices are read 25 more at a time, to the server's most", async () => {
  api.get.mockResolvedValueOnce(answer([mixed], { more: true }));
  await show();
  api.get.mockResolvedValueOnce(answer([mixed], { more: true, limit: 50 }));
  await act(async () => { fireEvent.click(screen.getByTestId("notification-deliveries-more")); });
  expect(api.get.mock.calls[1][1].params).toEqual({ limit: 50 });
  for (const n of [75, 100]) {
    api.get.mockResolvedValueOnce(answer([mixed], { more: true, limit: n }));
    await act(async () => { fireEvent.click(screen.getByTestId("notification-deliveries-more")); });
  }
  expect(api.get.mock.calls.map((call) => call[1].params.limit)).toEqual([25, 50, 75, 100]);
  expect(screen.queryByTestId("notification-deliveries-more")).toBeNull();
  expect(screen.getByTestId("notification-deliveries-card")).toHaveTextContent("Showing the 100 most recent.");
});

// The card starts again for a new barn (its key), so the old read's answer lands nowhere.
test("a late answer for the barn read before a barn change is never shown", async () => {
  let release;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
  const view = await show();
  mockUser = { id: "manager-1", role: "barn_manager", barn_id: "barn-2" };
  api.get.mockRejectedValueOnce(err(403));
  await act(async () => { view.rerender(<NotificationDeliveriesCard className="mt-6" />); });
  await act(async () => { release(answer([mixed])); });
  expect(screen.queryByTestId("notification-deliveries-card")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);
});

// Phone notifications PR 1: a task notice's phone pushes are counted on their own (channel push), each state in words.
// "Accepted" is the phone notification service taking it; nothing records that it reached a phone or was read.
test("phone pushes are counted on their own, each state in words, and none reads as delivered", async () => {
  api.get.mockResolvedValue(answer([mixed, event("ev-phone", {
    in_app: { created: 9, read: 0, guardian_copies: 0, held: 0 },
    push: { states: { accepted: 2, failed: 1, not_configured: 1, no_device: 1, deferred: 1, turned_off: 1,
      outcome_unknown: 1, sending: 1, not_sent: 2 }, not_sent: { account_not_active: 1, notice_gone: 1 } },
  })]));
  await show();
  const row = screen.getByTestId("delivery-event-ev-phone");
  const pushes = within(row).getByTestId("delivery-phone-ev-phone");
  const words = (state) => within(pushes).getByTestId(`delivery-ev-phone-push-${state}`).textContent;
  expect(words("accepted")).toBe("Accepted by the phone notification service2 people");
  expect(words("failed")).toBe(`Not sent: the phone notification service refused it or an error stopped it1 person${NOT_AGAIN}`);
  expect(words("not_configured")).toBe("Not sent: phone notifications weren't set up when this was handled1 person");
  expect(words("no_device")).toBe("Not sent: no phone is signed in to get notifications1 person");
  expect(words("deferred")).toBe("Waiting for their quiet hours to end1 person");
  expect(words("turned_off")).toBe("Not sent: they turned this off for their phone1 person");
  expect(words("outcome_unknown")).toBe("Outcome not known1 personNot sent again automatically. Check with the person if it matters.");
  expect(words("sending")).toBe("Being sent1 person");
  expect(words("not-sent-account_not_active")).toBe("Not sent: the account isn't active1 person");
  expect(words("not-sent-notice_gone")).toBe("Not sent: the notice was removed before it went1 person");
  expect(within(pushes).queryByTestId("delivery-ev-phone-push-not_sent")).toBeNull();   // listed by why, not as a bare count
  expect(row.textContent).not.toMatch(/deliver/i);
  expect(row).toHaveTextContent("Phone:");
  // An event with no push adds no phone line.
  expect(screen.queryByTestId("delivery-phone-ev-mixed")).toBeNull();
  expect(screen.getByTestId("delivery-event-ev-mixed")).not.toHaveTextContent("Phone:");
});
