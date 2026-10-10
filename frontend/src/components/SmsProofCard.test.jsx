// Directive 36: the founder's SMS proof from Settings, hashes only.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import SmsProofCard from "./SmsProofCard";

test("sends the proof to the entered number and shows status and hashes, never the number", async () => {
  api.post.mockResolvedValue({ data: { ok: true, status: "queued", message_sid_hash: "abcdef1234567890", phone_hash: "0123456789abcdef" } });
  render(<SmsProofCard />);
  expect(screen.getByTestId("sms-proof-send")).toBeDisabled();
  await userEvent.type(screen.getByTestId("sms-proof-phone"), "(816) 555-0100");
  await userEvent.click(screen.getByTestId("sms-proof-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/notifications/sms/proof-send", { phone_number: "(816) 555-0100" }));
  const result = await screen.findByTestId("sms-proof-result");
  expect(result).toHaveTextContent("queued");
  expect(result).toHaveTextContent("abcdef123456");
  expect(result).not.toHaveTextContent("555");
  expect(toast.success).toHaveBeenCalled();
});

test("a refusal while SMS is off is shown as the server's reason", async () => {
  api.post.mockRejectedValue({ response: { data: { detail: "Twilio SMS sending is not enabled/configured" } } });
  render(<SmsProofCard />);
  await userEvent.type(screen.getByTestId("sms-proof-phone"), "8165550100");
  await userEvent.click(screen.getByTestId("sms-proof-send"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Twilio SMS sending is not enabled/configured"));
  expect(screen.queryByTestId("sms-proof-result")).not.toBeInTheDocument();
});
