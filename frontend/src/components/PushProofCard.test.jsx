// A7: the founder's push proof from Settings, token hash only.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import PushProofCard from "./PushProofCard";

beforeEach(() => { api.post.mockReset(); toast.success.mockReset(); toast.error.mockReset(); });

const sentIds = () => api.post.mock.calls.map((call) => call[1].request_id);

test("sends the proof to the caller's own device and shows the provider and token hash", async () => {
  api.post.mockResolvedValue({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456", message: "A barn update is ready" } });
  render(<PushProofCard />);
  await userEvent.click(screen.getByTestId("push-proof-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/notifications/push-proof/send-me", { request_id: expect.any(String) }));
  const result = await screen.findByTestId("push-proof-result");
  expect(result).toHaveTextContent("fcm");
  expect(result).toHaveTextContent("abcdef123456");
  expect(toast.success).toHaveBeenCalled();
});

test("no registered device is explained as a sign-in step, not an error code", async () => {
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: "No enabled push token registered" } } });
  render(<PushProofCard />);
  await userEvent.click(screen.getByTestId("push-proof-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Sign in on the EquineSync app")));
  expect(screen.queryByTestId("push-proof-result")).not.toBeInTheDocument();
});

test("a server refusal is shown as the server's reason", async () => {
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: "fcm_not_configured" } } });
  render(<PushProofCard />);
  await userEvent.click(screen.getByTestId("push-proof-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("fcm_not_configured"));
});

// FF-01-R010 item 6: a retry after an unknown outcome reuses the request id, so
// the server replays the earlier send instead of pushing the phone again.
test("a retry after no answer, a 5xx or 'already being sent' reuses the same request id", async () => {
  api.post
    .mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce({ response: { status: 504, data: {} } })
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: "This proof notification is already being sent. Try again in a moment." } } })
    .mockResolvedValueOnce({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456", replayed: true } });
  render(<PushProofCard />);
  for (let i = 0; i < 4; i += 1) {
    await userEvent.click(screen.getByTestId("push-proof-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(i + 1));
    await waitFor(() => expect(screen.getByTestId("push-proof-send")).not.toBeDisabled());
  }
  const ids = sentIds();
  expect(new Set(ids).size).toBe(1);
  expect(ids[0]).toMatch(/^[A-Za-z0-9_.:-]{8,80}$/);
  expect(await screen.findByTestId("push-proof-result")).toHaveTextContent("abcdef123456");
});

test("after a success or a definite refusal the next click is a new request", async () => {
  api.post
    .mockResolvedValueOnce({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456" } })
    .mockRejectedValueOnce({ response: { status: 404, data: { detail: "No enabled push token registered" } } })
    .mockResolvedValueOnce({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456" } });
  render(<PushProofCard />);
  for (let i = 0; i < 3; i += 1) {
    await userEvent.click(screen.getByTestId("push-proof-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(i + 1));
    await waitFor(() => expect(screen.getByTestId("push-proof-send")).not.toBeDisabled());
  }
  const ids = sentIds();
  expect(new Set(ids).size).toBe(3);
});

test("when the server says the earlier send may have arrived, the next click is a deliberate new send", async () => {
  const unknown = "The earlier proof notification may already have reached your phone. Press Send again to send a new one.";
  api.post
    .mockRejectedValueOnce({ response: { status: 502, data: { detail: "FCM push proof failed" } } })
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: unknown } } })
    .mockResolvedValueOnce({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456" } });
  render(<PushProofCard />);
  for (let i = 0; i < 3; i += 1) {
    await userEvent.click(screen.getByTestId("push-proof-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(i + 1));
    await waitFor(() => expect(screen.getByTestId("push-proof-send")).not.toBeDisabled());
  }
  const ids = sentIds();
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[1]);
  expect(toast.error).toHaveBeenCalledWith(unknown);
});

test("a 503 that is not the server's own 'push not configured' keeps the request id", async () => {
  api.post
    .mockRejectedValueOnce({ response: { status: 503, data: "Service Unavailable" } })
    .mockResolvedValueOnce({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456", replayed: true } });
  render(<PushProofCard />);
  for (let i = 0; i < 2; i += 1) {
    await userEvent.click(screen.getByTestId("push-proof-send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(i + 1));
    await waitFor(() => expect(screen.getByTestId("push-proof-send")).not.toBeDisabled());
  }
  const ids = sentIds();
  expect(ids[0]).toBe(ids[1]);
});
