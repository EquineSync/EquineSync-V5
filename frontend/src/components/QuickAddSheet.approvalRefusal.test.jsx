// FF-30-R001 PR A (COMMS_FEATURES=approved_template_issuance): creating a request from a template that isn't approved
// is refused cleanly (the server marks it quick_add_rejected and writes nothing). The sheet shows the server's words and
// keeps what was entered, and may be submitted again.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import QuickAddSheet from "./QuickAddSheet";
import { api } from "../lib/api";

const mockPreserve = jest.fn(), mockUpdate = jest.fn(), mockComplete = jest.fn();
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn" } }) }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true,
  preserve: mockPreserve, update: mockUpdate, complete: mockComplete, guardLocalLeave: action => action() }) }));

const CREATE_REFUSED = "This template isn't approved for issuing yet, so no request was created. Issuing waits on template "
  + "approval, which isn't set up: who approves an agreement template is still being decided.";
const props = { open: true, endpoint: "/document-signatures/requests", title: "Create document request", onClose: jest.fn(),
  fields: [{ key: "template_id", label: "Template", required: true }], testidPrefix: "document-request-add" };

beforeEach(() => { jest.clearAllMocks(); sessionStorage.clear(); [mockPreserve, mockUpdate, mockComplete].forEach(m => m.mockResolvedValue(true)); });

test("a request from a template that isn't approved is refused in the server's words, and the input is kept", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { code: "quick_add_rejected", detail: {
    code: "approval_profile_needed", dependency: "template_approval_policy", message: CREATE_REFUSED } } } });
  render(<QuickAddSheet {...props} />);
  fireEvent.change(screen.getByLabelText("Template"), { target: { value: "tpl-1" } });
  fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByText(CREATE_REFUSED)).toBeInTheDocument();
  expect(screen.getByLabelText("Template")).toHaveValue("tpl-1");
  expect(screen.getByText("Add")).toBeEnabled();
  expect(mockComplete).not.toHaveBeenCalled();
});
