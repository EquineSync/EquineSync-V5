// FF-13-R001 (D1): a horse's training programs, the owner side's decision and End.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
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
  listing([{ ...proposed, effective_from: "2099-01-01", effective_to: "2099-06-30" }]);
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
  listing([proposed]);
  render(<TrainingEnrollmentsPanel horseId="h1" />);
  expect(await screen.findByRole("button", { name: /^Accept these terms/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Decline/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^End/ })).toBeInTheDocument();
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
