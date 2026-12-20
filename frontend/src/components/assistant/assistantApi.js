// The in-app AI assistant's three requests (backend routes/assistant_chat.py) and how a refusal reads on screen.
// Nothing here is queued or kept: a request that fails is simply not sent again (lib/api.js queues nothing by itself).
import { api, fmtTime } from "../../lib/api";

export const AVAILABILITY_PATH = "/assistant/chat/availability";
export const CHAT_PATH = "/assistant/chat";
export const REPORTS_PATH = "/assistant/chat/reports";

// The plan page a person in their own workspace goes to when the server says they have no plan (unpaid_workspace).
export const PLAN_PATH = "/billing/subscription";
export const UNPAID_WORKSPACE_CODE = "unpaid_workspace";

export const readAvailability = () => api.get(AVAILABILITY_PATH);
export const askQuestion = ({ question, earlier }) => api.post(CHAT_PATH, { question, earlier });
export const reportAnswer = (body) => api.post(REPORTS_PATH, body);

export const NO_CONNECTION = "No connection. Nothing was sent: try again when you're back online.";
export const NOT_SENT = "That couldn't be sent. Please try again.";
export const NOT_AVAILABLE_HERE = "The AI assistant isn't available on this account.";

function resetWords(resetsAt) {
  const time = resetsAt ? fmtTime(resetsAt) : "";
  return time && time !== "—" ? ` The daily reset is at ${time}.` : "";
}

// What a failed request means for the person: { message, choosePlan, dailyLimit, off }.
// - off: the assistant is switched off (404): the screen shows nothing of it.
// - choosePlan: a person in their own workspace with no plan, who can choose one (the plan page link).
// - dailyLimit: today's questions are used up; ``message`` says when they come back.
// The words are the server's where it sends them; otherwise this screen's own.
export function refusalOf(error) {
  const response = error?.response;
  if (!response) {
    if (error?.refusedOnReturn) return { message: NOT_SENT };
    return { message: NO_CONNECTION, offline: true };
  }
  const { status } = response;
  const detail = response.data?.detail;
  const code = String(response.headers?.["x-refusal-code"] || "");
  const words = typeof detail === "string" ? detail : (typeof detail?.message === "string" ? detail.message : "");
  if (status === 404) return { message: NOT_AVAILABLE_HERE, off: true };
  if (status === 429 && detail?.code === "daily_limit") {
    return { message: `${words || NOT_SENT}${resetWords(detail.resets_at)}`, dailyLimit: true };
  }
  if (status === 403 && code === UNPAID_WORKSPACE_CODE) return { message: words || NOT_AVAILABLE_HERE, choosePlan: true };
  if (status === 422) return { message: NOT_SENT };
  return { message: words || NOT_SENT };
}
