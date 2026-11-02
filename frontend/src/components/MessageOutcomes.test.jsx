// FF-28-R009: the sender sees each recipient's own states and what to do for
// anyone the message did not reach; nothing claims "delivered".
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: () => "today" }));
import { api } from "../lib/api";
import MessageOutcomes from "./MessageOutcomes";

const VIEW = {
  message_id: "m1", recorded: true,
  counts: { recipients: 3, available: 1, not_available: 1, guardian_instead: 1, notified: 1, not_notified: 0, acknowledged: 0 },
  recipients: [
    { key: "k-owner", name: "Olive Owner", in_app: "available", notice: "notified", acknowledged_at: null, actions: [] },
    { key: "k-far", name: "Far Away", in_app: "not_available", notice: null, acknowledged_at: null,
      actions: ["They may not be able to read messages in this barn. Check that they are a current member here."] },
    { key: "k-kid", name: "Kit Kid", in_app: "guardian_instead", notice: null, acknowledged_at: null,
      actions: ["Their guardian receives this message instead."] },
  ],
  channels_note: "Email and text are not sent for messages; people read them in EquineSync.",
};

beforeEach(() => jest.clearAllMocks());

test("nothing is fetched until Recipients is opened; then each person's states and actions show", async () => {
  api.get.mockResolvedValue({ data: VIEW });
  render(<MessageOutcomes messageId="m 1" requestContext={{ ctx: 1 }} testId="out" />);
  expect(api.get).not.toHaveBeenCalled();
  const toggle = screen.getByTestId("out-toggle");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(api.get).toHaveBeenCalledWith("/messages/m%201/outcomes", { ctx: 1 });
  expect(await screen.findByTestId("out-counts")).toHaveTextContent(
    "1 of 3 can read it in EquineSync · 1 may not be able to read it here · 1 through their guardian · 1 notice sent · 0 acknowledged");
  expect(screen.getByTestId("out-row-k-owner")).toHaveTextContent("Olive Owner: Can read it in EquineSync · Notice sent · Not yet acknowledged");
  expect(screen.getByTestId("out-row-k-far")).toHaveTextContent("Check that they are a current member here.");
  expect(screen.getByTestId("out-row-k-kid")).toHaveTextContent("Guardian receives it instead");
  expect(screen.getByTestId("out").textContent.toLowerCase()).not.toContain("delivered");
});

test("a message with no tracked recipients says what it was; an unavailable read says so", async () => {
  const note = "Sent to everyone who can see this barn's messages; individual recipients are not tracked for announcements.";
  api.get.mockResolvedValueOnce({ data: { ...VIEW, recorded: false, recipients: [], scope: "barn_wide", scope_note: note } });
  const { unmount } = render(<MessageOutcomes messageId="old" testId="out" />);
  await userEvent.click(screen.getByTestId("out-toggle"));
  expect(await screen.findByTestId("out-scope")).toHaveTextContent(note);
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  render(<MessageOutcomes messageId="nope" testId="out" />);
  await userEvent.click(screen.getByTestId("out-toggle"));
  expect(await screen.findByRole("status")).toHaveTextContent("Recipient details are not available here.");
});
