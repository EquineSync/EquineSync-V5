import React from "react";
import { render, screen, within } from "@testing-library/react";
import AiAutomation from "./AiAutomation";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (value) => value }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: async () => true, update: async () => true, complete: async () => true, guardLeave: (action) => action() }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../components/OfficialRecordsSection", () => () => <div>Official records</div>);

test("legacy capture claims stay unverified while original payload and reviewed work remain intact", async () => {
  const job = {
    id: "legacy-voice", source_type: "voice_transcript", status: "draft_ready", review_status: "pending_review",
    output_version: "a".repeat(64), draft_result: {
      voice_capture_context: { hands_free: true, screen_locked_or_multitasking: true, source_quality: "uncertain transcript" },
      voice_review_boundary: { hands_free_capture_supported: true, official_work_ticket_save_allowed_after_review: true },
      draft_work_ticket_candidates: [{ title: "Synthetic cabinet handle", details: "Loose handle" }],
    },
  };
  const before = JSON.stringify(job);
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("usage-policy") ? {} : { jobs: [job] } }));
  render(<AiAutomation />);
  const preview = within(await screen.findByTestId("ai-draft-expanded-voice-capture-legacy-voice"));
  expect(preview.getByText("Voice Transcript Draft")).toBeInTheDocument();
  expect(preview.getByText(/hands free: Not verified/)).toBeInTheDocument();
  expect(preview.getByText(/screen locked or multitasking: Not verified/)).toBeInTheDocument();
  expect(preview.getByText(/hands free capture supported: false/)).toBeInTheDocument();
  expect(screen.getByTestId("ai-voice-hands-free-copy-legacy-voice")).toHaveTextContent("Audio recording is not available here.");
  expect(screen.getByTestId("ai-voice-original-draft-warning-legacy-voice")).toHaveTextContent("Original AI draft. Capture claims below are unverified");
  const raw = JSON.parse(screen.getByTestId("ai-draft-result-legacy-voice").textContent);
  expect(raw).toEqual(job.draft_result);
  expect(raw.voice_capture_context.hands_free).toBe(true);
  expect(screen.getByTestId("ai-draft-official-save-open-work-legacy-voice")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(JSON.stringify(job)).toBe(before);
});
