// The in-app AI assistant's requests (backend routes/assistant_chat.py) and how a refusal reads on screen.
// Nothing here is queued or kept: a request that fails is simply not sent again (lib/api.js queues nothing by itself).
import { api, fmtTime } from "../../lib/api";

export const AVAILABILITY_PATH = "/assistant/chat/availability";
export const CHAT_PATH = "/assistant/chat";
export const REPORTS_PATH = "/assistant/chat/reports";
export const PERMISSION_PATH = "/assistant/chat/permission";

// The plan page a person in their own workspace goes to when the server says they have no plan (unpaid_workspace).
export const PLAN_PATH = "/billing/subscription";
export const UNPAID_WORKSPACE_CODE = "unpaid_workspace";
// The account has not allowed its questions to go to the AI provider, or has withdrawn that (perhaps on another device).
export const PERMISSION_NEEDED_CODE = "assistant_permission_needed";
// The notice this screen showed is not the current one, or the permission changed on another device meanwhile.
const ASK_AGAIN_CODES = ["notice_changed", "permission_changed"];

export const readAvailability = () => api.get(AVAILABILITY_PATH);
export const askQuestion = ({ question, earlier }) => api.post(CHAT_PATH, { question, earlier });
export const reportAnswer = (body) => api.post(REPORTS_PATH, body);
// ``version`` is the notice this screen showed; both answer with where the permission stands (permissionOf).
export const allowAssistant = (version) => api.post(PERMISSION_PATH, { version });
export const withdrawPermission = () => api.delete(PERMISSION_PATH);

// The server's own answer on the permission, or null when there is none that can be shown. The notice comes with it
// whether or not it is given, so a permission withdrawn elsewhere can be asked for again without another read.
export function permissionOf(value) {
  if (typeof value?.given !== "boolean" || typeof value.version !== "string") return null;
  const notice = Array.isArray(value.notice) ? value.notice.filter((words) => typeof words === "string" && words) : [];
  return notice.length ? { given: value.given, version: value.version, notice } : null;
}

// A request with no answer may still have reached the server, so these words don't say that nothing was sent.
export const NO_CONNECTION = "No answer from EquineSync. Check your connection and try again.";
export const NOT_SENT = "That couldn't be sent. Please try again.";
export const NOT_AVAILABLE_HERE = "The AI assistant isn't available on this account.";

function resetWords(resetsAt) {
  const time = resetsAt ? fmtTime(resetsAt) : "";
  return time && time !== "—" ? ` The daily reset is at ${time}.` : "";
}

// What a failed request means for the person: { message, choosePlan, dailyLimit, off, askPermission, offline }.
// - off: the assistant is switched off (404): the screen shows nothing of it.
// - choosePlan: a person in their own workspace with no plan, who can choose one (the plan page link).
// - dailyLimit: today's questions are used up; ``message`` says when they come back.
// - askPermission: the permission is to be asked for (again): the screen shows the notice.
// - offline: no answer came back.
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
  if (status === 403 && code === PERMISSION_NEEDED_CODE) return { message: words || NOT_SENT, askPermission: true };
  if (status === 409 && ASK_AGAIN_CODES.includes(detail?.code)) return { message: words || NOT_SENT, askPermission: true };
  if (status === 422) return { message: NOT_SENT };
  return { message: words || NOT_SENT };
}
