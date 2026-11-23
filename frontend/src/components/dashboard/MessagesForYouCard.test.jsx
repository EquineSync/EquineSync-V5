// FF-01-R003 (R003-3), the lead (23 Nov 2026), SQ3: the operating center's scoped communication. "Words true to today's
// code. The only read state the app has is acknowledgment, so the line says what it counts: 'Messages to you not yet
// acknowledged: N'. Never 'unread'." The latest 3 subjects, an as-of and the link to /messaging. "A failed read shows
// 'Unavailable' with its as-of, never 0."
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import MessagesForYouCard from "./MessagesForYouCard";

const AS_OF = "2026-11-23T15:00:00+00:00";
const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><MessagesForYouCard /></MemoryRouter>);
const card = () => screen.getByTestId("messages-for-you-card");
beforeEach(() => { jest.clearAllMocks(); });

test("it says what it counts, in today's words, with the latest subjects, its as-of and a link to Messages", async () => {
  api.get.mockResolvedValue({ data: { count: 4, as_of: AS_OF, latest: [
    { id: "m3", subject: "Farrier moved to Friday", created_at: "2026-11-23T14:00:00+00:00" },
    { id: "m2", subject: "Hay delivery", created_at: "2026-11-23T13:00:00+00:00" },
    { id: "m1", subject: "Arena closed", created_at: "2026-11-23T12:00:00+00:00" }] } });
  show();
  await settle();
  expect(api.get).toHaveBeenCalledWith("/messages/unread-summary", expect.anything());
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: 4");
  expect(card()).not.toHaveTextContent(/unread/i);
  expect([...card().querySelectorAll("[data-testid^='messages-for-you-subject-']")].map((row) => row.textContent))
    .toEqual(["Farrier moved to Friday", "Hay delivery", "Arena closed"]);
  expect(within(card()).getByTestId("messages-for-you-as-of").querySelector("time")).toHaveAttribute("dateTime", AS_OF);
  expect(within(card()).getByRole("link", { name: /Open Messages/ })).toHaveAttribute("href", "/messaging");
});

test("none waiting says 0, with its as-of", async () => {
  api.get.mockResolvedValue({ data: { count: 0, as_of: AS_OF, latest: [] } });
  show();
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: 0");
});

test("a failed read says Unavailable with the time it was tried, never 0, and can be tried again", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } })
    .mockResolvedValueOnce({ data: { count: 2, as_of: AS_OF, latest: [] } });
  show();
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  expect(screen.getByTestId("messages-for-you-count")).not.toHaveTextContent(/: 0/);
  expect(within(card()).getByTestId("messages-for-you-as-of")).toHaveTextContent(/Checked/);
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: 2");
});

test.each([[{}], [{ count: "4", latest: [] }], [{ count: -1, latest: [] }], [{ count: 2, latest: "x" }], [[]]])(
  "an answer in the wrong shape %p is Unavailable, never a number it did not give", async (data) => {
    api.get.mockResolvedValue({ data });
    show();
    await settle();
    expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  });

test("an answer with no as-of is Unavailable: a count is never shown without when it was read", async () => {
  api.get.mockResolvedValue({ data: { count: 2, latest: [] } });
  show();
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
});

test("a retry in flight says so and cannot be pressed twice", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockReturnValueOnce(new Promise(() => {}));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
});

test("the as-of is said in the barn's zone when the screen knows it", async () => {
  api.get.mockResolvedValue({ data: { count: 0, latest: [], as_of: "2026-11-23T17:00:00+00:00" } });
  render(<MemoryRouter><MessagesForYouCard timezone="America/Denver" /></MemoryRouter>);
  await settle();
  expect(screen.getByTestId("messages-for-you-as-of")).toHaveTextContent(/10:00\sAM.*(MT|MST|GMT-7)/);
});

test("a refused read hides the card", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  show();
  await settle();
  expect(screen.queryByTestId("messages-for-you-card")).toBeNull();
});

// CodeRabbit (#1691).
test.each([["not-a-time"], ["2026-11-23"]])("an as-of that is not a time (%p) is Unavailable, never a count with a blank time",
  async (asOf) => {
    api.get.mockResolvedValue({ data: { count: 2, latest: [], as_of: asOf } });
    show();
    await settle();
    expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  });

test("a subject that is not text is Unavailable, never a card that breaks; a missing one reads 'Message'", async () => {
  api.get.mockResolvedValueOnce({ data: { count: 1, as_of: AS_OF, latest: [{ id: "m1", subject: { text: "Hay" } }] } })
    .mockResolvedValueOnce({ data: { count: 1, as_of: AS_OF, latest: [{ id: "m2" }] } });
  const view = show();
  await settle();
  expect(screen.getByTestId("messages-for-you-count")).toHaveTextContent("Messages to you not yet acknowledged: Unavailable");
  view.unmount();
  show();
  await settle();
  expect(screen.getByTestId("messages-for-you-subject-m2")).toHaveTextContent("Message");
});
