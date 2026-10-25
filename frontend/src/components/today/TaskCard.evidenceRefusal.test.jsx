// FF-39-R013: a task with private evidence is submitted only when every file
// can be referenced. If one cannot, nothing is submitted, the recovered
// evidence stays, and the person is told why.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
const mockFiles = { ready: true, busy: false, files: [], preserve: jest.fn(), reference: jest.fn() };
const mockRecovery = { flush: jest.fn(), complete: jest.fn() };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../hooks/useCareEditor", () => () => ({ locked: false, busy: false, pending: false, capture: () => () => true, recovery: mockRecovery }));
jest.mock("../../hooks/usePrivateAttachments", () => () => mockFiles);
jest.mock("../CareEditorStatus", () => () => null);
import TaskCard from "./TaskCard";

const task = { id: "groom-task", category: "grooming", title: "Groom", status: "due", scheduled_at: "2026-10-25T12:00:00Z", linked_horse_ids: [] };

beforeEach(() => { jest.clearAllMocks(); mockFiles.preserve.mockReset(); mockFiles.reference.mockReset(); });

test("an evidence file that cannot be referenced blocks submission and keeps the evidence", async () => {
  mockFiles.preserve.mockResolvedValue({ attachment_id: "file-1", name: "hoof.jpg" });
  mockFiles.reference.mockRejectedValue(new Error("Preserve all private file bytes before attaching them."));
  const complete = jest.fn(async () => true);
  render(<TaskCard task={task} horses={{}} onComplete={complete} onSkip={jest.fn()} syncStateForTask={() => null} />);
  fireEvent.change(screen.getByTestId("task-evidence-input-groom-task"), { target: { files: [new File(["x"], "hoof.jpg", { type: "image/jpeg" })] } });
  await screen.findByText(/1 evidence file preserved privately/);
  fireEvent.click(screen.getByTestId("complete-btn-groom-task"));
  await screen.findByText("Preserve all private file bytes before attaching them.");
  expect(complete).not.toHaveBeenCalled();
  expect(mockRecovery.flush).not.toHaveBeenCalled();
  expect(mockRecovery.complete).not.toHaveBeenCalled();
  expect(screen.getByText(/1 evidence file preserved privately/)).toBeInTheDocument();
});
