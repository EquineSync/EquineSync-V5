// FF-38-R011 O2: the owner's drafted message joins the compose box; recipients are never touched,
// written text is never replaced, and input held for a send stays exactly as sent.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-a", role: "horse_owner" } }) }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("../hooks/usePrivateAttachments",()=>({__esModule:true,default:()=>({files:[],ready:true,busy:false,clearDisplay:()=>{}})}));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
import { api } from "../lib/api";
import Messaging from "./Messaging";

const draft = { horse_id: null, subject: "Moving the lesson", body: "Could we move Saturday's lesson to Sunday?" };
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(path => Promise.resolve({ data: path.startsWith("/ai/owner-message/capabilities")
    ? { enabled: true, configured: true, may_draft: true } : [] }));
});
const ask = async () => {
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: "ask to move Saturday's lesson" } });
  fireEvent.click(screen.getByText("Draft my message"));
};

test("an empty compose box takes the drafted subject and message, and nothing is sent", async () => {
  api.post.mockImplementation(path => Promise.resolve({ data: path === "/ai/owner-message/prepare" ? { draft, sent: false, recipients_drafted: false } : {} }));
  render(<Messaging />);
  await ask();
  await screen.findByText(/choose who it goes to, and send it yourself/);
  expect(screen.getByPlaceholderText("Subject")).toHaveValue("Moving the lesson");
  expect(screen.getByPlaceholderText("Message…")).toHaveValue(draft.body);
  expect(api.post.mock.calls.map(([path]) => path)).toEqual(["/ai/owner-message/prepare"]);
});

test("written text is kept: the subject stays and the draft is added below the message", async () => {
  api.post.mockResolvedValue({ data: { draft, sent: false, recipients_drafted: false } });
  render(<Messaging />);
  fireEvent.change(screen.getByPlaceholderText("Subject"), { target: { value: "My subject" } });
  fireEvent.change(screen.getByPlaceholderText("Message…"), { target: { value: "Hi Pat," } });
  await ask();
  await waitFor(() => expect(screen.getByPlaceholderText("Message…")).toHaveValue(`Hi Pat,\n\n${draft.body}`));
  expect(screen.getByPlaceholderText("Subject")).toHaveValue("My subject");
});
