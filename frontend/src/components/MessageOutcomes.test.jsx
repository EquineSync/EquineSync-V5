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
    { user_id: "owner", name: "Olive Owner", in_app: "available", notice: "notified", acknowledged_at: null, channels: {}, actions: [] },
    { user_id: "far", name: "Far Away", in_app: "not_available", notice: null, acknowledged_at: null, channels: {},
      actions: ["They cannot read messages in this barn now. Check that they are a current member here."] },
    { user_id: "kid", name: "Kit Kid", in_app: "guardian_instead", notice: null, acknowledged_at: null, channels: {},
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
    "1 of 3 can read it in EquineSync · 1 cannot read it here · 1 through their guardian · 1 notice sent · 0 acknowledged");
  expect(screen.getByTestId("out-row-owner")).toHaveTextContent("Olive Owner: Can read it in EquineSync · Notice sent · Not yet acknowledged");
  expect(screen.getByTestId("out-row-far")).toHaveTextContent("Check that they are a current member here.");
  expect(screen.getByTestId("out-row-kid")).toHaveTextContent("Guardian receives it instead");
  expect(screen.getByTestId("out").textContent.toLowerCase()).not.toContain("delivered");
});

test("a message from before outcomes were recorded says so; an unavailable read says so", async () => {
  api.get.mockResolvedValueOnce({ data: { ...VIEW, recorded: false, recipients: [] } });
  const { unmount } = render(<MessageOutcomes messageId="old" testId="out" />);
  await userEvent.click(screen.getByTestId("out-toggle"));
  expect(await screen.findByTestId("out-not-recorded")).toBeInTheDocument();
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  render(<MessageOutcomes messageId="nope" testId="out" />);
  await userEvent.click(screen.getByTestId("out-toggle"));
  expect(await screen.findByRole("status")).toHaveTextContent("Recipient details are not available here.");
});
