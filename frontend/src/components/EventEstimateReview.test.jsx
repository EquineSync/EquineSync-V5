import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import EventEstimateReviews from "./EventEstimateReview";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const personal = "/event-estimate-designations";
const party = "/training-events/e1/estimate/r1/designations";
const coaching = { label: "Coaching", kind: "coaching", basis: "per_rider", cents: 15000, inputs: { amount_cents: 15000 },
  method: "150.00 per rider" };
const expired = { estimate_version: "share-first", state: "shared", total_cents: 15000, lines: [coaching],
  shared_at: "2026-11-01T12:00:00+00:00", responded_at: null, expired_at: "2026-12-01T12:00:00+00:00" };
const subject = { event_id: "e1", rider_id: "r1", barn_name: "TC Barn", event_title: "Show", rider_name: "Ada" };
const nomination = { items: [], ambiguous_choices: false, can_address: true, version: 5, status: "active",
  own_nomination: true, own_nominee_name: "Sam" };
let answers;

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async url => {
    if (!(url in answers)) throw Error("Unexpected read " + url);
    return { data: answers[url] };
  });
});

function shown(stamp) {
  return new Date(stamp).toLocaleString().replace(/\s+/g, " ").trim();
}

function payer(review) {
  mockUser = { id: "sam", role: "barn_owner", barn_id: "local", minor_status: "adult" };
  const assigned = { id: "ada-show", version: 4, status: "active", barn_name: "TC Barn", event_title: "Show", rider_name: "Ada" };
  answers = { [personal]: { items: [assigned] }, [personal + "/subjects"]: { items: [] },
    [personal + "/" + assigned.id + "/review"]: review };
  render(<EventEstimateReviews />);
}

function sender(choices) {
  mockUser = { id: "ada", role: "rider", barn_id: "local", minor_status: "adult" };
  answers = { [personal]: { items: [] }, [personal + "/subjects"]: { items: [subject] }, [party + "/choices"]: choices };
  render(<EventEstimateReviews />);
}

test("FF-36-R001 the payer sees an estimate that expired unanswered as expired, with nothing left to answer", async () => {
  payer({ current: null, history: [expired], can_send_again: true });
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  const heading = await screen.findByRole("heading", { name: "Expired Estimate · $150.00" });
  const view = within(heading.closest("section"));
  expect(view.getByText(/^Expired with no response/, { selector: "p" })).toBeVisible();
  expect(view.getByText(shown(expired.expired_at), { selector: "time" })).toHaveAttribute("datetime", expired.expired_at);
  expect(screen.getByText("This estimate expired after 30 days with no answer. It can be sent to you again.",
    { normalizer: text => text.replace(/\s+/g, " ").trim() })).toBeVisible();
  expect(screen.queryByText("Superseded before response")).toBeNull();
  expect(screen.queryByText("There are no current shared estimate lines.")).toBeNull();
  expect(screen.queryByRole("button", { name: /Reviewed for planning|Decline estimate|Share current estimate/ })).toBeNull();
});

test("FF-36-R001 the payer is not told an expired estimate can be sent to them again once it can't be", async () => {
  payer({ current: null, history: [expired] });
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  expect(await screen.findByRole("heading", { name: "Expired Estimate · $150.00" })).toBeVisible();
  expect(screen.getByText("There are no current shared estimate lines.")).toBeVisible();
  expect(screen.queryByText(/sent\s+to\s+you\s+again/)).toBeNull();
});

test("FF-36-R001 an estimate superseded before it expired still reads as superseded", async () => {
  const superseded = { ...expired, expired_at: undefined };
  payer({ current: null, history: [superseded] });
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  await screen.findByRole("heading", { name: "Superseded Estimate · $150.00" });
  expect(screen.getByText("Superseded before response")).toBeVisible();
  expect(screen.getByText("There are no current shared estimate lines.")).toBeVisible();
  expect(screen.queryByText(/expired/i)).toBeNull();
});

test.each([
  ["an answered estimate", { ...expired, state: "declined", responded_at: "2026-11-02T12:00:00+00:00" }],
  ["an unreadable time", { ...expired, expired_at: "soon" }],
])("FF-36-R001 a review whose expiry is on %s is not shown", async (_, row) => {
  payer({ current: null, history: [row] });
  fireEvent.click(await screen.findByRole("button", { name: "View estimate" }));
  expect(await screen.findByText(/Estimate review is unavailable/)).toBeVisible();
  expect(screen.queryByRole("heading", { name: /Estimate ·/ })).toBeNull();
});

test("FF-36-R001 the family member who sent it sends the expired estimate again, once", async () => {
  const stamp = "2026-12-01T12:00:00+00:00";
  sender({ ...nomination, estimate_expired_at: stamp });
  api.post.mockImplementationOnce(async () => {
    answers[party + "/choices"] = nomination;
    return { data: { id: "ada-show", version: 5, status: "active" } };
  });
  fireEvent.click(await screen.findByRole("button", { name: "Manage nomination" }));
  const said = await screen.findByText(/^The estimate expired/, { selector: "p" });
  expect(said).toHaveTextContent("with no answer. You can send it again.");
  expect(within(said).getByText(shown(stamp), { selector: "time" })).toHaveAttribute("datetime", stamp);
  fireEvent.click(screen.getByRole("button", { name: "Send Again" }));
  expect(await screen.findByText("Estimate sent again.")).toBeVisible();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Send Again" })).toBeNull());
  expect(screen.queryByText(/^The estimate expired/)).toBeNull();
  expect(api.post.mock.calls.map(([url, body]) => [url, body])).toEqual([
    [party + "/send-again", { version: 5, request_id: expect.stringMatching(/\S/) }]]);
});

test.each([
  ["no expiry", nomination],
  ["an unreadable expiry", { ...nomination, estimate_expired_at: "soon" }],
])("FF-36-R001 a nomination with %s offers nothing to send again", async (_, choices) => {
  sender(choices);
  fireEvent.click(await screen.findByRole("button", { name: "Manage nomination" }));
  if (choices.estimate_expired_at) expect(await screen.findByText(/Estimate review is unavailable/)).toBeVisible();
  else expect(await screen.findByText("Your nomination · Sam")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Send Again" })).toBeNull();
  expect(screen.queryByText(/expired/i)).toBeNull();
});
