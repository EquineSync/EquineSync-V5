// FF-27-R011: the restrict and lift form's submit button follows the same checks as sending
// (AdminDirectoryReview.jsx sendTool: a listing id, and the reason, plus the notice for a restriction).
// Clearing the listing id after choosing a tool leaves the form open, so its button must not stay enabled.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import AdminDirectoryReview from "./AdminDirectoryReview";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockUser = { id: "admin-1", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockContext = { capture: () => () => true, requestConfig: { _expectedUser: "admin-1" } };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const QUEUE = "/admin/provider-directory/queue";
const MINE = "/directory/reviews/mine";
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => (url === QUEUE || url === MINE
    ? Promise.resolve({ data: { items: [] } })
    : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } })));
});

test("clearing the listing id after filling in a restriction disables Restrict until an id is given again", async () => {
  render(<AdminDirectoryReview />);
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  fill("Reason (the provider doesn't see this)", "Why");
  fill("Notice (the provider sees this on their listing card)", "What they see");
  const save = screen.getByTestId("admin-directory-tool-save");
  expect(save).toBeEnabled();
  fill("Listing id", "   ");
  expect(save).toBeDisabled();
  fill("Listing id", "pls_1");
  expect(save).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});
