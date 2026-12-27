// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a guardian answers a child's request to join another
// barn. Agreeing makes the join; declining needs a second press, and the barn sees only that it was declined.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const mockAuth = { user: { id: "parent_pat", guardian_first_joins: true } };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
import { api } from "../lib/api";
import GuardianJoinAsks, { ASK_FALLBACK, ASK_INTRO } from "./GuardianJoinAsks";

const ROBIN = { id: "gjw_1", child_name: "Robin Vale", barn_name: "Willow Creek", role: "rider",
  asked_at: "2026-12-24T12:00:00+00:00", expires_at: "2026-12-31T12:00:00+00:00" };
const refused = (status, detail) => Promise.reject({ response: { status, data: { detail } } });

beforeEach(() => {
  jest.clearAllMocks();
  mockAuth.user = { id: "parent_pat", guardian_first_joins: true };
  try { sessionStorage.clear(); } catch { /* jsdom */ }
  api.get.mockResolvedValue({ data: { items: [ROBIN] } });
});

test("with the switch off nothing is read or shown", async () => {
  mockAuth.user = { id: "parent_pat" };
  render(<GuardianJoinAsks />);
  await new Promise((r) => setTimeout(r, 0));
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId("guardian-join-asks")).toBeNull();
});

test("a guardian with nothing to answer sees nothing", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  render(<GuardianJoinAsks />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invites/guardian-asks"));
  expect(screen.queryByTestId("guardian-join-asks")).toBeNull();
});

test("the request names the child, the barn and the role, and agreeing sends the answer", async () => {
  api.post.mockResolvedValue({ data: { id: "gjw_1", answer: "agreed", child_name: "Robin", barn_name: "Willow Creek", items: [] } });
  render(<GuardianJoinAsks />);
  const card = await screen.findByTestId("guardian-join-asks");
  expect(card).toHaveTextContent("Join Requests");
  expect(card).toHaveTextContent(ASK_INTRO);
  expect(screen.getByTestId("guardian-ask-what-gjw_1")).toHaveTextContent("Robin Vale wants to join Willow Creek as a rider.");
  fireEvent.click(screen.getByTestId("guardian-ask-agree-gjw_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/guardian-asks/gjw_1/agree"));
  expect(await screen.findByTestId("guardian-join-asks-notice")).toHaveTextContent("Robin has joined Willow Creek.");
  expect(screen.queryByTestId("guardian-ask-gjw_1")).toBeNull();
});

test("declining asks once more before it is sent, and Cancel sends nothing", async () => {
  api.post.mockResolvedValue({ data: { id: "gjw_1", answer: "declined", child_name: "Robin", barn_name: "Willow Creek", items: [] } });
  render(<GuardianJoinAsks />);
  fireEvent.click(await screen.findByTestId("guardian-ask-decline-gjw_1"));
  const confirm = screen.getByTestId("guardian-ask-confirm-gjw_1");
  expect(confirm).toHaveTextContent("Decline this request? Robin Vale won't join Willow Creek from this invitation.");
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("guardian-ask-decline-gjw_1"));
  fireEvent.click(screen.getByTestId("guardian-ask-decline-yes-gjw_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invites/guardian-asks/gjw_1/decline"));
  expect(await screen.findByTestId("guardian-join-asks-notice"))
    .toHaveTextContent("Robin won't join Willow Creek from this invitation.");
});

test("a request answered meanwhile says so above the list, which is read again", async () => {
  api.post.mockImplementation(() => refused(409, "This request was already answered."));
  render(<GuardianJoinAsks />);
  fireEvent.click(await screen.findByTestId("guardian-ask-agree-gjw_1"));
  expect(await screen.findByTestId("guardian-join-asks-notice")).toHaveTextContent("This request was already answered.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("an answer that can't be confirmed stays on its row and says to reload", async () => {
  api.post.mockImplementation(() => Promise.reject(new Error("network")));
  render(<GuardianJoinAsks />);
  fireEvent.click(await screen.findByTestId("guardian-ask-agree-gjw_1"));
  const row = screen.getByTestId("guardian-ask-gjw_1");
  expect(await within(row).findByRole("alert")).toHaveTextContent(ASK_FALLBACK);
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("Later hides the requests for this visit", async () => {
  render(<GuardianJoinAsks />);
  fireEvent.click(await screen.findByTestId("guardian-join-asks-later"));
  expect(screen.queryByTestId("guardian-join-asks")).toBeNull();
  expect(sessionStorage.getItem("guardian-join-asks-hidden")).toBe("1");
});
