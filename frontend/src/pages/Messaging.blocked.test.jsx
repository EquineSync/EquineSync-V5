// FD-2026-09-20-27: a minor-safety refusal shows the sender why and what
// resolves it; any other failure is a plain error toast.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager" } }) }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));

jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>({files:[],ready:true,busy:false,clearDisplay:()=>{}})}));
import { toast } from "sonner";
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
import { api } from "../lib/api";
import Messaging from "./Messaging";

const notice = {
  code: "minor_safety_block", reason: "unknown_age", resolve_role: "barn_admin",
  title: "Message not sent: a student's age is not on file",
  why: "A student linked to a recipient of this message has no birthdate on file.",
  how_to_resolve: "Open the student's profile and enter the birthdate. Then send the message again.",
  students: [{ id: "sp-1", display_name: "Pilot Minor unknown age" }],
};

async function fillAndSend() {
  await userEvent.type(screen.getByPlaceholderText("Subject"), "Show entry");
  await userEvent.type(screen.getByPlaceholderText("Message…"), "Entries close Friday");
  await userEvent.click(screen.getByTestId("message-send"));
}

beforeEach(() => { api.get.mockResolvedValue({ data: [] }); api.post.mockReset(); toast.error.mockReset(); });

test("a refusal with a notice renders the reason, the fix and the student", async () => {
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: { code: "COMMUNICATION_BLOCKED", message: "x", notice } } } });
  render(<Messaging />);
  await fillAndSend();
  const banner = await screen.findByTestId("message-blocked-notice");
  expect(banner).toHaveTextContent("a student's age is not on file");
  expect(banner).toHaveTextContent("enter the birthdate");
  expect(screen.getByTestId("message-blocked-students")).toHaveTextContent("Pilot Minor unknown age");
  expect(toast.error).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("message-blocked-dismiss"));
  await waitFor(() => expect(screen.queryByTestId("message-blocked-notice")).toBeNull());
});

test("any other failure is a plain error toast", async () => {
  api.post.mockRejectedValue({ response: { status: 500, data: { detail: "Server error" } } });
  render(<Messaging />);
  await fillAndSend();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Server error"));
  expect(screen.queryByTestId("message-blocked-notice")).toBeNull();
});

test("C47: a refusal for messaging a minor shows its message and the hint", async () => {
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: { code: "MINOR_MESSAGING_NOT_PERMITTED",
    message: "Only trainers, and barn owners or managers who run a training program, can message a rider under 18. You can message their guardian instead.",
    hint: "If you run a training program, turn on \"Runs a training program\" for your account in Settings." } } } });
  render(<Messaging />);
  await fillAndSend();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("You can message their guardian instead. If you run a training program")));
});
