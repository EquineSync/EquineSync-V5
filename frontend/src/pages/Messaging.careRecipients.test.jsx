import React from "react";
import { fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import Messaging from "./Messaging";
import { api } from "../lib/api";
const mockOptions = [], mockPreserve = jest.fn(), mockComplete = jest.fn();
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: () => {} }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => { mockOptions.push(options); return { ready: true, status: "account", preserve: mockPreserve, complete: mockComplete }; } }));
const current = { horse: { id: "horse", name: "Juniper" }, context_version: "current", contacts: [{ user_id: "owner", name: "Alex Owner", role: "horse_owner", relation: "owner", required_guardians: [] }] };
beforeEach(() => {
  jest.clearAllMocks(); mockOptions.length = 0; mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true);
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/messages/recipient-contexts" ? { horses: [{ id: "horse", name: "Juniper" }] } : path === "/messages/recipients" ? current : [] }));
  api.post.mockResolvedValue({ data: { id: "message-1" } });
});
const fill = () => { fireEvent.change(screen.getByPlaceholderText("Subject"), { target: { value: "Current care" } }); fireEvent.change(screen.getByPlaceholderText("Message…"), { target: { value: "Retained message" } }); };
test("ordinary composer explicitly sends only after selected current contacts are reviewed", async () => {
  render(<Messaging />); fill(); await screen.findByRole("option", { name: "Juniper" });
  await act(async () => {
    fireEvent.change(screen.getByLabelText("Horse care context"), { target: { value: "horse" } });
  });
  fireEvent.click(await screen.findByLabelText(/Alex Owner/));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.objectContaining({ horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "current", body: "Retained message", request_id: expect.any(String) }), expect.objectContaining({ _expectedUser: "manager", _expectedBarn: "barn" })));
});
test("restored selection does not send or silently accept a changed care context", async () => {
  render(<Messaging />);
  await act(async () => [...mockOptions].reverse().find(options => options.adapter === "message_composer").onRestore({ form: { subject: "Recovered", body: "Recovered text", visibility: "staff_only", horse_id: "horse", selected_recipient_ids: ["owner"], recipient_context_version: "previous" } }));
  await screen.findByRole("button", { name: "Confirm current recipients" });
  fireEvent.click(screen.getByTestId("message-send"));
  expect(await screen.findByText(/Review current care recipients before sending/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled(); expect(screen.getByPlaceholderText("Message…")).toHaveValue("Recovered text");
  fireEvent.click(screen.getByRole("button", { name: "Confirm current recipients" }));
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
});
