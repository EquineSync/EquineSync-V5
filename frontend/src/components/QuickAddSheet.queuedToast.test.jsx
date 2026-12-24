// FF-39-R004: an incident report saved to the device's queue says what happens next, true online and offline.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import QuickAddSheet from "./QuickAddSheet";
import { enqueue } from "../lib/writeQueue";

const mockComplete = jest.fn();
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn" } }) }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true,
  // Plain functions: CRA resets every jest.fn() before each test.
  preserve: async () => true, update: async () => true, complete: (...args) => mockComplete(...args),
  guardLocalLeave: (action) => action() }) }));

const props = { open: true, endpoint: "/incidents", title: "Report Incident", queueKind: "incident",
  fields: [{ key: "description", label: "What happened", required: true }], onClose: jest.fn() };
let online;
beforeEach(() => {
  mockComplete.mockResolvedValue(true);
  enqueue.mockResolvedValue("queued-1");
  online = true;
  Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => online });
});
const save = () => {
  render(<QuickAddSheet {...props} />);
  fireEvent.change(screen.getByLabelText("What happened"), { target: { value: "Cut on the left fore" } });
  fireEvent.click(screen.getByText("Add"));
};

test("connected, the report is said to be sending now", async () => {
  save();
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Saved. Sending now."));
  expect(enqueue).toHaveBeenCalledWith("incident", expect.objectContaining({ path: "/incidents" }));
});

test("offline, the report is said to wait on this device until the connection returns", async () => {
  online = false;
  save();
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Saved on this device. It will be sent when the connection returns."));
});
