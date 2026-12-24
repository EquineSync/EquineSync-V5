// FF-21-R005 PR 2: correcting a recorded task outcome. The server decides who may (task.recorded.can_correct on Today's
// read, from the same rule its route applies); this sends the correction and reads its history. A correction is sent
// online only: it changes a record someone else may already rely on, so it is never queued to land later unseen.
import { api } from "./api";

// One id per correction the person starts, kept across retries so a resend replays the same correction.
export const newCorrectionId = () => {
  const random = typeof crypto !== "undefined" && crypto.randomUUID ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  return `fix-${random}`;
};

export async function sendCorrection(taskId, { client_correction_id, completion_id, outcome, reason }) {
  const { data } = await api.post(`/tasks/${encodeURIComponent(taskId)}/outcome-corrections`,
    { client_correction_id, completion_id, outcome, reason });
  return data;
}

export async function readCorrections(taskId) {
  const { data } = await api.get(`/tasks/${encodeURIComponent(taskId)}/outcome-corrections`);
  return Array.isArray(data?.items) ? data.items : [];
}

// The server's own words where it gave them (no change, the C65 hold, another record already closing the task).
export const NOT_SAVED = "The correction wasn't saved. Check your connection and try again.";
export function refusalWords(error) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  return NOT_SAVED;
}
