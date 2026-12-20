// G1 WS-E communications: attachments ride the send, and a reader acknowledges once.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager" } }) }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn().mockResolvedValue("abc"), putToIntent: jest.fn().mockResolvedValue(undefined) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>{const React=require("react");const [files,setFiles]=React.useState([]);return {files,ready:true,busy:false,clearDisplay:()=>setFiles([]),messageAttachment:async()=>({attachment_id:"att1"}),preserve:async file=>{const value={attachment_id:"private-file",name:file.name,state:"ready"};setFiles([value]);return value;}};}}));
import { api } from "../lib/api";
import Messaging from "./Messaging";

const inbox = [
  { id: "m1", subject: "Farrier Friday", body: "Bring Comet in", visibility: "staff_only", from_user_id: "other", from_name: "Max", created_at: "x", read_by: [], attachments: [{ id: "a1", filename: "schedule.pdf" }] },
  { id: "m2", subject: "Mine", body: "Sent by me", visibility: "staff_only", from_user_id: "me", from_name: "Me", created_at: "x", read_by: [{ user_id: "other", name: "Max", at: "x" }], attachments: [] },
];

test("a reader acknowledges another's message; the sender sees who read theirs", async () => {
  api.get.mockResolvedValue({ data: inbox });
  api.post.mockResolvedValue({ data: {} });
  render(<Messaging />);
  expect(await screen.findByTestId("message-ack-m1")).toBeInTheDocument();
  expect(screen.getByTestId("message-read-by-m2")).toHaveTextContent("Acknowledged by Max");
  expect(screen.getByTestId("message-read-by-m2")).not.toHaveTextContent("Read by");
  expect(screen.queryByTestId("message-ack-m2")).not.toBeInTheDocument();
  expect(screen.getByTestId("message-attachment-a1")).toHaveTextContent("schedule.pdf");
  fireEvent.click(screen.getByTestId("message-ack-m1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/m1/read", { expected_version: 1 }, expect.objectContaining({ _expectedUser: "me" })));
});

test("sending explicitly attaches the already preserved bytes by stable identity", async () => {
  api.get.mockResolvedValue({ data: [] });
  api.post.mockImplementation((url) => {
    if (url === "/messages/attachments/upload-intent") return Promise.resolve({ data: { attachment: { id: "att1" }, upload: { upload_url: "stub", upload_method: "STUB" } } });
    return Promise.resolve({ data: { id: "m-new" } });
  });
  render(<Messaging />);
  await screen.findByTestId("message-form");
  fireEvent.change(screen.getByPlaceholderText("Subject"), { target: { value: "Vet report" } });
  fireEvent.change(screen.getByPlaceholderText("Message…"), { target: { value: "Attached" } });
  const file = new File(["%PDF"], "report.pdf", { type: "application/pdf" });
  fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [file] } });
  expect(await screen.findByTestId("message-attachment-names")).toHaveTextContent("report.pdf");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("message-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages", expect.objectContaining({ subject: "Vet report", body: "Attached", visibility: "staff_only", attachment_ids: ["att1"], request_id: expect.any(String) }), expect.objectContaining({ _expectedUser: "me" })));
});

test("FF-31-R002 PR C: a withheld file shows in words, with no name and nothing to open", async () => {
  api.get.mockResolvedValue({ data: [{ ...inbox[0], attachments: [{ id: "a1", filename: "schedule.pdf" }, { id: "a2", withheld: true }] }] });
  render(<Messaging />);
  expect(await screen.findByTestId("message-attachment-withheld-a2")).toHaveTextContent("File withheld");
  expect(screen.queryByTestId("message-attachment-a2")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /withheld/i })).not.toBeInTheDocument();
  expect(screen.getByTestId("message-attachment-a1")).toHaveTextContent("schedule.pdf");
});
