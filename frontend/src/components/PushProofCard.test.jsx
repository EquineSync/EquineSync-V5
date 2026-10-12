// A7: the founder's push proof from Settings, token hash only.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import PushProofCard from "./PushProofCard";

test("sends the proof to the caller's own device and shows the provider and token hash", async () => {
  api.post.mockResolvedValue({ data: { ok: true, provider: "fcm", token_hash: "abcdef123456", message: "A barn update is ready" } });
  render(<PushProofCard />);
  await userEvent.click(screen.getByTestId("push-proof-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/notifications/push-proof/send-me"));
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
