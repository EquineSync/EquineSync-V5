// FF-13-R001 (D1, D2): a horse's training programs, the owner side's decision, End, and hand-over.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { api } from "../lib/api";
import TrainingEnrollmentsPanel from "./TrainingEnrollmentsPanel";

const TERMS = { name: "Five-day flat program", discipline: "Dressage", update_cadence: "weekly",
                commitment: { sessions_per_week: 5, days: ["mon", "tue"] },
                exception_policy: "A session the trainer cancels is made up within the week." };
const proposed = { id: "ten_1", version: 1, state: "proposed", terms: TERMS, terms_version: 3, trainer_name: "Tess",
                   effective_from: "2099-01-01", effective_to: null, can: { accept: true, decline: true, end: true } };
const running = { ...proposed, id: "ten_2", state: "accepted", decided_at: "2026-11-01T00:00:00+00:00",
                  can: { accept: false, decline: false, end: true } };
const ended = { ...proposed, id: "ten_3", state: "ended", decided_at: "2026-10-01T00:00:00+00:00",
                end_reason: "Season over", can: { accept: false, decline: false, end: false } };
const NOTE = "Enrollment is not ownership. Nothing here charges or changes a fee.";

const listing = (items) => api.get.mockResolvedValue({ data: { horse_id: "h1", items, note: NOTE } });
const refusedWith = (status, detail) => Object.assign(new Error("refused"), { response: { status, data: { detail } } });

beforeEach(() => { api.get.mockReset(); api.post.mockReset().mockResolvedValue({ data: {} }); });

test("the owner side reads the exact terms and accepts them, by version and terms version", async () => {
  listing([proposed]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  const item = await screen.findByTestId("training-enrollment-ten_1");
  expect(within(item).getByText("waiting for the owner")).toBeInTheDocument();
  expect(within(item).getByTestId("training-enrollment-terms")).toHaveTextContent("5 a week · Mon, Tue");
  expect(within(item).getByTestId("training-enrollment-terms")).toHaveTextContent(TERMS.exception_policy);
  await userEvent.click(screen.getByTestId("training-enrollment-accept-ten_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/training-enrollments/ten_1/decision");
  expect(body).toMatchObject({ decision: "accept", version: 1, terms_version: 3 });
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(await screen.findByTestId("training-enrollments-notice")).toHaveTextContent("Accepted.");
});

test("a decline sends no terms version", async () => {
  listing([proposed]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-decline-ten_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ decision: "decline", version: 1 });
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("terms_version");
});

test("only what the backend says this viewer may do is offered", async () => {
  listing([{ ...proposed, can: { accept: false, decline: false, end: true } }, { ...running, can: { accept: false, decline: false, end: false } }]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await screen.findByTestId("training-enrollment-ten_1");
  expect(screen.queryByTestId("training-enrollment-accept-ten_1")).toBeNull();
  expect(screen.queryByTestId("training-enrollment-decline-ten_1")).toBeNull();
  expect(screen.getByTestId("training-enrollment-end-ten_1")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollment-end-ten_2")).toBeNull();
});

test("End asks for the last day and a reason, and sends them", async () => {
  listing([running]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-end-ten_2"));
  const day = screen.getByTestId("training-enrollment-end-date");
  await userEvent.clear(day);
  await userEvent.type(day, "2099-03-31");
  await userEvent.click(screen.getByTestId("training-enrollment-end-submit"));
  expect(api.post).not.toHaveBeenCalled();   // no reason yet
  expect(screen.getByTestId("training-enrollments-notice")).toHaveTextContent("Say why and from which day it ends.");
  await userEvent.type(screen.getByTestId("training-enrollment-end-reason"), "Season over");
  await userEvent.click(screen.getByTestId("training-enrollment-end-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/training-enrollments/ten_2/end");
  expect(body).toMatchObject({ version: 1, effective_to: "2099-03-31", reason: "Season over" });
});

test("a network failure keeps the same request for the retry; a refusal makes the next try new", async () => {
  listing([proposed]);
  api.post.mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce(refusedWith(409, { code: "changed", message: "This record changed. Review it again." }))
    .mockResolvedValue({ data: {} });
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-accept-ten_1"));
  expect(await screen.findByTestId("training-enrollments-notice")).toHaveTextContent("it will not be done twice");
  await userEvent.click(screen.getByTestId("training-enrollment-accept-ten_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
  expect(await screen.findByText("This record changed. Review it again.")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("training-enrollment-accept-ten_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});

test("a hand-over names the training it moves from and whose agreement it waits on", async () => {
  // The owner side sent it, so agreed by sending: it may still decline, and isn't offered Accept again.
  const handover = { ...proposed, id: "ten_4", handover_from_enrollment_id: "ten_2", handover_reason: "Moving to jumping",
                     terms: { ...TERMS, name: "Jumping program" }, owner_accepted_at: "2026-11-09T00:00:00+00:00",
                     can: { accept: false, decline: true, end: true } };
  listing([running, handover]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  const item = await screen.findByTestId("training-enrollment-ten_4");
  expect(within(item).getByTestId("training-enrollment-handover-ten_4"))
    .toHaveTextContent("Hand-over from Five-day flat program. Reason: Moving to jumping");
  expect(within(item).getByText("waiting for the trainer")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollment-accept-ten_4")).toBeNull();
  expect(screen.getByTestId("training-enrollment-decline-ten_4")).toBeInTheDocument();
});

test("End on a proposal that hasn't started yet offers its first day, never a day before it", async () => {
  listing([{ ...proposed, effective_from: "2099-01-01", effective_to: "2099-06-30", can: { end: true } }]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-end-ten_1"));
  expect(screen.getByTestId("training-enrollment-end-date")).toHaveValue("2099-01-01");
});

test("End on running training with no last day offers today, the viewer's date", async () => {
  listing([{ ...running, effective_from: "2020-01-01", effective_to: null }]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-end-ten_2"));
  const d = new Date();
  const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  expect(screen.getByTestId("training-enrollment-end-date")).toHaveValue(today);
});

test("the toggles keep their disclosure marker", async () => {
  listing([running, ended]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await screen.findByTestId("training-enrollment-ten_2");
  for (const summary of document.querySelectorAll("summary")) expect(summary.className).not.toMatch(/\bflex\b/);
});

test("End on training whose last day has passed offers that last day", async () => {
  listing([{ ...running, effective_from: "2020-01-01", effective_to: "2020-06-30" }]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-end-ten_2"));
  expect(screen.getByTestId("training-enrollment-end-date")).toHaveValue("2020-06-30");
});

test("the accessible names start with the words on the buttons", async () => {
  listing([proposed, { ...running, can: { end: true, handover: true } },
           { ...proposed, id: "ten_5", handover_from_enrollment_id: "ten_2",
             can: { trainer_accept: true, trainer_decline: true } }, { ...proposed, id: "ten_8", can: { end: true } }]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  expect(await screen.findByRole("button", { name: /^Accept these terms/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Decline Five/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Withdraw/ })).toHaveTextContent(/^Withdraw$/);   // ten_8 hasn't run
  expect(screen.getByRole("button", { name: /^End/ })).toHaveTextContent(/^End$/);             // ten_2 runs
  expect(screen.getByRole("button", { name: /^Hand over/ })).toHaveTextContent(/^Hand over$/);
  expect(screen.getByRole("button", { name: /^Accept into my program/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Decline the hand-over/ })).toBeInTheDocument();
});

test("earlier training sits apart, and an ended one says why", async () => {
  listing([running, ended]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  const earlier = await screen.findByTestId("training-enrollments-earlier");
  expect(within(earlier).getByText("Ended: Season over")).toBeInTheDocument();
  expect(screen.getByText(NOTE)).toBeInTheDocument();
});

test.each([403, 404])("the panel hides itself when the list answers %i", async (status) => {
  api.get.mockRejectedValue(refusedWith(status, "Not found"));
  const { container } = render(<TrainingEnrollmentsPanel horseId="h1" />);
  // It renders nothing while loading too, so let the refusal arrive before looking.
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  expect(api.get).toHaveBeenCalled();
  expect(screen.queryByText(/could not be loaded/)).toBeNull();
  expect(container).toBeEmptyDOMElement();
});

test("a list that couldn't load says so and offers a retry", async () => {
  api.get.mockRejectedValueOnce(refusedWith(500, "boom")).mockResolvedValue({ data: { items: [proposed], note: NOTE } });
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByText("Try again"));
  expect(await screen.findByTestId("training-enrollment-ten_1")).toBeInTheDocument();
});

// ---------------------------------------------------------------- D2: hand-over from the screen

const JUMPING = { ...TERMS, name: "Jumping program", discipline: "Show jumping",
                  exception_policy: "A missed session is not made up." };
const option = { id: "tp_9", terms_version: 7, terms: JUMPING, trainer_name: "Jo" };
const handing = { ...running, effective_from: "2020-01-01",
                  can: { accept: false, decline: false, end: true, handover: true } };
const viewerToday = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
// One change event per field: typing a character at a time is slow enough to time out under a loaded run.
const fill = (testId, value) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
// The list and the hand-over options both come by GET; answer each by its path.
const serve = (items, options) => api.get.mockImplementation((url) => (url.endsWith("/handover-options")
  ? (typeof options === "function" ? options(url) : Promise.resolve({ data: { enrollment_id: "ten_2", items: options } }))
  : Promise.resolve({ data: { horse_id: "h1", items, note: NOTE } })));

test("Hand over is offered only where the backend says so", async () => {
  serve([running, { ...handing, id: "ten_6" }], [option]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await screen.findByTestId("training-enrollment-ten_2");
  expect(screen.queryByTestId("training-enrollment-handover-start-ten_2")).toBeNull();
  expect(screen.getByTestId("training-enrollment-handover-start-ten_6")).toBeInTheDocument();
});

test("Hand over lists the programs it could move to with their exact terms, and sends the chosen one", async () => {
  serve([handing], [option]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  expect(api.get).toHaveBeenCalledWith("/training-enrollments/ten_2/handover-options");
  const form = screen.getByTestId("training-enrollment-handover-form-ten_2");
  const choice = await within(form).findByTestId("training-enrollment-handover-option-tp_9");
  expect(within(form).getByText("Jumping program · Jo")).toBeInTheDocument();
  expect(within(form).getByTestId("training-enrollment-terms")).toHaveTextContent(JUMPING.exception_policy);
  expect(screen.getByTestId("training-enrollment-handover-from")).toHaveValue(viewerToday());
  fill("training-enrollment-handover-reason", "Moving to jumping");
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  expect(api.post).not.toHaveBeenCalled();   // no program chosen yet
  expect(screen.getByTestId("training-enrollments-notice")).toHaveTextContent("Choose a program");
  await userEvent.click(choice);
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/training-enrollments/ten_2/handover");
  expect(body).toMatchObject({ program_id: "tp_9", terms_version: 7, version: 1, effective_from: viewerToday(),
                               reason: "Moving to jumping" });
  expect(body).not.toHaveProperty("effective_to");   // left open
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(await screen.findByTestId("training-enrollments-notice")).toHaveTextContent("Hand-over sent.");
  expect(screen.queryByTestId("training-enrollment-handover-form-ten_2")).toBeNull();
});

test("a hand-over sends its end date and needs a reason", async () => {
  serve([handing], [option]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-option-tp_9"));
  fill("training-enrollment-handover-from", "2099-02-01");
  fill("training-enrollment-handover-to", "2099-05-31");
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  expect(api.post).not.toHaveBeenCalled();   // no reason yet
  fill("training-enrollment-handover-reason", "   ");
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  expect(api.post).not.toHaveBeenCalled();   // spaces are no reason
  fill("training-enrollment-handover-reason", "  Spring jumping  ");
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ effective_from: "2099-02-01", effective_to: "2099-05-31",
                                                    reason: "Spring jumping" });
});

test("a hand-over of training that began today is offered from tomorrow, never before", async () => {
  const d = new Date(`${viewerToday()}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  const tomorrow = d.toISOString().slice(0, 10);
  serve([{ ...handing, effective_from: viewerToday() }], [option]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  expect(screen.getByTestId("training-enrollment-handover-from")).toHaveValue(tomorrow);
  expect(screen.getByTestId("training-enrollment-handover-from")).toHaveAttribute("min", tomorrow);
});

test("the start's only floor is the day after the training began, as the viewer's today may be off the barn's", async () => {
  serve([handing], [option]);   // began 2020-01-01
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  expect(screen.getByTestId("training-enrollment-handover-from")).toHaveAttribute("min", "2020-01-02");
  expect(screen.getByTestId("training-enrollment-handover-from")).toHaveValue(viewerToday());
});

test("a refused hand-over closes the form once the list no longer offers it", async () => {
  let offered = true;
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/handover-options")
    ? { data: { items: [option] } }
    : { data: { items: [{ ...handing, can: { ...handing.can, handover: offered } }], note: NOTE } }));
  api.post.mockImplementation(() => { offered = false; return Promise.reject(refusedWith(409, { code: "not_running", message: "Only training that is running can be handed over." })); });
  const { rerender } = render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-option-tp_9"));
  fill("training-enrollment-handover-reason", "Moving to jumping");
  await userEvent.click(screen.getByTestId("training-enrollment-handover-submit"));
  expect(await screen.findByText("Only training that is running can be handed over.")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByTestId("training-enrollment-handover-form-ten_2")).toBeNull());
  // Offered again on a later load: the button is back, and no old form returns with it.
  offered = true;
  rerender(<TrainingEnrollmentsPanel horseId="h2" />);   // a new load (the mock answers any horse the same)
  expect(await screen.findByTestId("training-enrollment-handover-start-ten_2")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollment-handover-form-ten_2")).toBeNull();
});

test("an answer arriving after Not now says nothing", async () => {
  const pending = [];
  serve([handing], () => new Promise((resolve, reject) => pending.push({ resolve, reject })));
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  await userEvent.click(screen.getByText("Not now"));
  await act(async () => { pending[0].reject(refusedWith(409, { code: "changed", message: "This record changed." })); });
  expect(screen.queryByTestId("training-enrollments-notice")).toBeNull();
});

test("with nowhere to move it the form says so and can't be sent", async () => {
  serve([handing], []);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  expect(await screen.findByTestId("training-enrollment-handover-none")).toBeInTheDocument();
  expect(screen.getByTestId("training-enrollment-handover-submit")).toBeDisabled();
});

test("a refused options list shows the backend's words", async () => {
  serve([handing], () => Promise.reject(refusedWith(409, { code: "not_running", message: "Only training that is running can be handed over." })));
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  expect(await screen.findByText("Only training that is running can be handed over.")).toBeInTheDocument();
  expect(screen.queryByText(/Loading the programs/)).toBeNull();
  expect(screen.getByTestId("training-enrollment-handover-submit")).toBeDisabled();
});

test("a slower refusal for a form since reopened says nothing over the new one", async () => {
  const pending = [];
  serve([handing], () => new Promise((resolve, reject) => pending.push({ resolve, reject })));
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  await userEvent.click(screen.getByText("Not now"));
  await userEvent.click(screen.getByTestId("training-enrollment-handover-start-ten_2"));
  await act(async () => { pending[1].resolve({ data: { items: [option] } }); });
  await act(async () => { pending[0].reject(refusedWith(409, { code: "changed", message: "This record changed." })); });
  expect(screen.getByTestId("training-enrollment-handover-option-tp_9")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollments-notice")).toBeNull();
});

test("a slower answer for a form since reopened doesn't replace the new one", async () => {
  const pending = [];
  serve([handing], () => new Promise((resolve) => pending.push(resolve)));
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-handover-start-ten_2"));
  await userEvent.click(screen.getByText("Not now"));
  await userEvent.click(screen.getByTestId("training-enrollment-handover-start-ten_2"));
  expect(pending).toHaveLength(2);
  await act(async () => { pending[1]({ data: { items: [option] } }); });
  await act(async () => { pending[0]({ data: { items: [] } }); });
  expect(screen.getByTestId("training-enrollment-handover-option-tp_9")).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollment-handover-none")).toBeNull();
});

test("opening Hand over closes End, and opening End closes Hand over", async () => {
  serve([handing], [option]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-end-ten_2"));
  expect(screen.getByTestId("training-enrollment-end-form-ten_2")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("training-enrollment-handover-start-ten_2"));
  expect(screen.queryByTestId("training-enrollment-end-form-ten_2")).toBeNull();
  await userEvent.click(screen.getByTestId("training-enrollment-end-ten_2"));
  expect(screen.queryByTestId("training-enrollment-handover-form-ten_2")).toBeNull();
});

const arriving = { ...proposed, id: "ten_7", handover_from_enrollment_id: "ten_2", terms: JUMPING, terms_version: 7,
                   can: { accept: false, decline: false, end: false, handover: false,
                          trainer_accept: true, trainer_decline: true } };

test("the receiving trainer accepts into their program by the terms version they read", async () => {
  serve([running, arriving], []);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("training-enrollment-trainer-accept-ten_7"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/training-enrollments/ten_7/handover-decision");
  expect(body).toMatchObject({ decision: "accept", terms_version: 7, version: 1 });
  expect(await screen.findByTestId("training-enrollments-notice")).toHaveTextContent("Accepted into your program.");
});

test("the receiving trainer's decline sends no terms version, and an agreed trainer isn't offered Accept again", async () => {
  serve([running, { ...arriving, trainer_accepted_at: "2026-11-09T00:00:00+00:00",
                    can: { ...arriving.can, trainer_accept: false } }], []);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  await screen.findByTestId("training-enrollment-ten_7");
  expect(screen.queryByTestId("training-enrollment-trainer-accept-ten_7")).toBeNull();
  expect(screen.getByText("waiting for the owner")).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("training-enrollment-trainer-decline-ten_7"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe("/training-enrollments/ten_7/handover-decision");
  expect(api.post.mock.calls[0][1]).toMatchObject({ decision: "decline", version: 1 });
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("terms_version");
});

test.each([
  ["the owner side", { accept: true, decline: true, end: true }, "training-enrollment-decline-ten_7"],
  ["the receiving trainer", { end: true, trainer_accept: true, trainer_decline: true }, "training-enrollment-trainer-decline-ten_7"],
])("%s says no to a waiting hand-over with Decline, not Withdraw", async (_who, can, decline) => {
  serve([running, { ...arriving, can }], []);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  expect(await screen.findByTestId(decline)).toBeInTheDocument();
  expect(screen.queryByTestId("training-enrollment-end-ten_7")).toBeNull();
});

test("the sender withdraws a waiting hand-over through End, which says Withdraw", async () => {
  serve([running, { ...arriving, can: { end: true } }], []);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  const withdraw = await screen.findByTestId("training-enrollment-end-ten_7");
  expect(withdraw).toHaveTextContent(/^Withdraw$/);
  await userEvent.click(withdraw);
  expect(screen.getByTestId("training-enrollment-end-submit")).toHaveTextContent("Withdraw it");
  fill("training-enrollment-end-reason", "Not now");
  await userEvent.click(screen.getByTestId("training-enrollment-end-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe("/training-enrollments/ten_7/end");
  expect(await screen.findByTestId("training-enrollments-notice")).toHaveTextContent("Withdrawn.");
});
