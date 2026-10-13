import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import QuickAddSheet from "./QuickAddSheet";
import { api } from "../lib/api";
const mockPreserve = jest.fn(), mockUpdate = jest.fn(), mockComplete = jest.fn();
let mockOptions;
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => { mockOptions = options; return { status: "ready", ready: true, preserve: mockPreserve, update: mockUpdate, complete: mockComplete, guardLeave: (action) => action() }; } }));
const props = { open: true, endpoint: "/owners", title: "Add owner", fields: [{ key: "name", label: "Name", required: true }], onClose: jest.fn() };
beforeEach(() => { jest.clearAllMocks(); sessionStorage.clear(); mockPreserve.mockResolvedValue(true); mockUpdate.mockResolvedValue(true); mockComplete.mockResolvedValue(true); });
const enter = () => fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Private name" } });
test("unknown legacy copies are not imported or deleted", () => {
  sessionStorage.setItem("draft:/owners", "legacy private data"); render(<QuickAddSheet {...props} />);
  expect(screen.getByLabelText("Name")).toHaveValue("");
  expect(sessionStorage.getItem("draft:/owners")).toBe("legacy private data");
});
test("failed durable handoff prevents the POST and retains inputs", async () => {
  mockPreserve.mockRejectedValue(new Error("Private storage full")); render(<QuickAddSheet {...props} />); enter();
  fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("Private storage full");
  expect(api.post).not.toHaveBeenCalled(); expect(screen.getByLabelText("Name")).toHaveValue("Private name");
});
test("unknown POST outcome retains its durable marker and blocks repeat submission", async () => {
  api.post.mockRejectedValue(new Error("response lost")); render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  await screen.findByTestId("owners-add-error");
  expect(mockPreserve).toHaveBeenCalledWith({ form: { name: "Private name" }, submission: { state: "unknown", started_at: expect.any(String) } });
  expect(screen.getByText("Add")).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(1); expect(mockComplete).not.toHaveBeenCalled();
});
test("successful domain response completes recovery even when list refresh fails", async () => {
  api.post.mockResolvedValue({ data: { id: "record" } }); render(<QuickAddSheet {...props} onCreated={() => { throw new Error("refresh failed"); }} />); enter(); fireEvent.click(screen.getByText("Add"));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("record was accepted"); expect(api.post).toHaveBeenCalledTimes(1);
});
test("restoring an unresolved submission preserves raw form values and its hold", async () => {
  render(<QuickAddSheet {...props} />);
  await import("@testing-library/react").then(({ act }) => act(async () => { mockOptions.onRestore({ form: { name: "restored value", extra: null }, submission: { state: "unknown" } }); }));
  expect(screen.getByLabelText("Name")).toHaveValue("restored value"); expect(screen.getByText("Add")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
});
