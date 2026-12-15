import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => `at ${v}`, activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", role: "trainer", full_name: "Trainer" } }) }));
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "trainer", _expectedBarn: "barn" };
  return { __esModule: true, default: () => ({ requestContext, recovery: { ready: true }, busy: false, pending: false }) };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);

import { toast } from "sonner";
import { api } from "../lib/api";
import Messaging from "./Messaging";

beforeEach(() => {
  jest.clearAllMocks();
  let n = 0;
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { ...globalThis.crypto, randomUUID: jest.fn(() => `req-${++n}-0000`) } });
});

function message(extra = {}) {
  return { id: "m1", subject: "Saturday lesson", body: "Lesson moves to 11am.", from_user_id: "trainer", from_name: "Trainer",
    visibility: "owner_visible", created_at: "2026-10-27T09:00", attachments: [], read_by: [], ...extra };
}
const corrected = {
  correction_version: 2, corrected_at: "2026-10-27T10:00",
  correction_versions: [{ version: 1, body: "Lesson moves to 10am.", at: "2026-10-27T09:00", reason: null },
                        { version: 2, body: "Lesson moves to 11am.", at: "2026-10-27T10:00", reason: "Wrong time" }],
  read_by: [{ user_id: "owner", name: "Owner", at: "2026-10-27T09:30" }],
};

async function show(rows) {
  api.get.mockResolvedValue({ data: rows });
  await act(async () => { render(<Messaging />); });
}

test("a corrected message says so in text and shows the original on request", async () => {
  await show([message(corrected)]);
  const lineage = screen.getByTestId("message-lineage-m1");
  expect(lineage).toHaveTextContent("Corrected at 2026-10-27T10:00 · version 2");
  expect(screen.queryByText("Lesson moves to 10am.")).not.toBeInTheDocument();
  fireEvent.click(within(lineage).getByRole("button", { name: "Show original" }));
  expect(within(lineage).getByRole("button", { name: "Hide earlier versions" })).toHaveAttribute("aria-expanded", "true");
  expect(within(lineage).getByText("Lesson moves to 10am.")).toBeInTheDocument();
  expect(within(lineage).getByText("Original · at 2026-10-27T09:00")).toBeInTheDocument();
  expect(screen.getByTestId("message-read-by-m1")).toHaveTextContent("Acknowledged by Owner (an earlier version)");
});

test("a reader who acknowledged the earlier wording can acknowledge the correction", async () => {
  await show([message({ ...corrected, from_user_id: "owner", read_by: [{ user_id: "trainer", name: "Trainer", at: "2026-10-27T09:30" }] }),
              message({ id: "m2", ...corrected, from_user_id: "owner", read_by: [{ user_id: "trainer", name: "Trainer", at: "2026-10-27T09:30" },
                                                                                   { user_id: "trainer", name: "Trainer", at: "2026-10-27T10:30", version: 2 }] })]);
  expect(screen.getByTestId("message-ack-m1")).toBeInTheDocument();
  expect(screen.queryByTestId("message-acked-m1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("message-ack-m2")).not.toBeInTheDocument();
  expect(screen.getByTestId("message-acked-m2")).toBeInTheDocument();
  expect(screen.getByTestId("message-read-by-m2")).toHaveTextContent("Acknowledged by Trainer (an earlier version), Trainer");
});

test("staff acknowledge the wording on screen, and a newer correction is refused and re-read", async () => {
  await show([message({ ...corrected, id: "m3", from_user_id: "owner", from_name: "Owner" })]);
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This message was just corrected." } } });
  const reads = api.get.mock.calls.length;
  await act(async () => { fireEvent.click(screen.getByTestId("message-ack-m3")); });
  expect(api.post).toHaveBeenCalledWith("/messages/m3/read", { expected_version: 2 }, { _expectedUser: "trainer", _expectedBarn: "barn" });
  expect(toast.error).toHaveBeenCalledWith("This message was just corrected.");
  expect(api.get.mock.calls.length).toBeGreaterThan(reads);
});

test("an uncorrected message names its first wording too: a first correction is the usual case", async () => {
  await show([message({ id: "m4", from_user_id: "owner", from_name: "Owner" })]);
  api.post.mockResolvedValueOnce({ data: {} });
  await act(async () => { fireEvent.click(screen.getByTestId("message-ack-m4")); });
  expect(api.post).toHaveBeenCalledWith("/messages/m4/read", { expected_version: 1 }, { _expectedUser: "trainer", _expectedBarn: "barn" });
});

test("an uncorrected message and a malformed lineage show no label", async () => {
  await show([message(), message({ id: "m2", correction_versions: [{ version: 1, body: "x" }, { version: 2 }] })]);
  expect(screen.queryByTestId("message-lineage-m1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("message-lineage-m2")).not.toBeInTheDocument();
});

test("the author corrects only where the server offers it, with the expected version and a request id", async () => {
  await show([message({ can_correct: true, ...corrected }), message({ id: "m2", can_correct: false }), message({ id: "m3" })]);
  expect(screen.queryByTestId("message-correct-m2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("message-correct-m3")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("message-correct-m1"));
  const form = screen.getByTestId("message-correction-form-m1");
  const save = within(form).getByRole("button", { name: "Save correction" });
  expect(save).toBeDisabled();
  fireEvent.change(within(form).getByLabelText("Corrected message"), { target: { value: "Lesson moves to 11:30am." } });
  fireEvent.change(within(form).getByLabelText(/Reason/), { target: { value: " Typo " } });
  api.post.mockResolvedValue({ data: {} });
  await act(async () => { fireEvent.click(save); });
  expect(api.post).toHaveBeenCalledWith("/messages/m1/corrections",
    { body: "Lesson moves to 11:30am.", expected_version: 2, request_id: "req-3-0000", reason: "Typo" },
    expect.objectContaining({ _expectedUser: "trainer" }));
  expect(screen.queryByTestId("message-correction-form-m1")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("a refused correction keeps the editor open with the server's reason", async () => {
  await show([message({ can_correct: true })]);
  fireEvent.click(screen.getByTestId("message-correct-m1"));
  const form = screen.getByTestId("message-correction-form-m1");
  fireEvent.change(within(form).getByLabelText("Corrected message"), { target: { value: "New wording." } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "RECIPIENTS_CHANGED", message: "Send a new message instead." } } } });
  await act(async () => { fireEvent.click(within(form).getByRole("button", { name: "Save correction" })); });
  expect(within(form).getByRole("alert")).toHaveTextContent("Send a new message instead.");
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[0][1]).toEqual({ body: "New wording.", expected_version: 1, request_id: "req-2-0000" });
  // A retry of the same wording reuses the request id, so a lost reply cannot save twice.
  await act(async () => { fireEvent.click(within(form).getByRole("button", { name: "Save correction" })); });
  expect(api.post.mock.calls[1][1].request_id).toBe("req-2-0000");
  fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByTestId("message-correction-form-m1")).not.toBeInTheDocument();
});

test("the editor opens where crypto.randomUUID is missing", async () => {
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: {} });
  await show([message({ can_correct: true })]);
  fireEvent.click(screen.getByTestId("message-correct-m1"));
  const form = screen.getByTestId("message-correction-form-m1");
  fireEvent.change(within(form).getByLabelText("Corrected message"), { target: { value: "New wording." } });
  api.post.mockResolvedValue({ data: {} });
  await act(async () => { fireEvent.click(within(form).getByRole("button", { name: "Save correction" })); });
  expect(api.post.mock.calls[0][1].request_id).toMatch(/^correction-\d+-[a-z0-9]+$/);
});
