// FF-13-R001: what the program editor sends and how it reads the answers (backend/core/training_programs.py).
// Terms are a program's name, discipline, weekly commitment, update cadence and exception policy (clean_terms).

export const DAYS = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];
export const CADENCES = [["after_each_session", "After each session"], ["weekly", "Weekly"], ["none", "None"]];
export const STATUS = { draft: "Draft", active: "Published", archived: "Archived" };
// The roles that hold training:write by role, and of them the ones with barn-wide program authority (MANAGEMENT_ROLES).
// Anyone else on this page holds it by delegation: core/training_programs.py _access calls them a delegate.
export const MANAGEMENT = ["admin", "barn_manager"];
// A program's trainer is a current trainer or barn manager here (TRAINER_ROLES, _trainer_current).
export const TRAINER_ROLES = ["trainer", "barn_manager"];

export const actorKind = (user) => (MANAGEMENT.includes(user?.role) ? "management"
  : user?.role === "trainer" ? "trainer" : "delegate");

export const emptyTerms = { name: "", discipline: "", sessions: "", days: [], cadence: "", policy: "" };

export const formOf = (terms) => ({
  name: terms?.name || "", discipline: terms?.discipline || "",
  sessions: terms?.commitment?.sessions_per_week != null ? String(terms.commitment.sessions_per_week) : "",
  days: [...(terms?.commitment?.days || [])], cadence: terms?.update_cadence || "", policy: terms?.exception_policy || "",
});

// The body's terms in clean_terms's own shape and order, days in week order; an empty discipline is left out.
export function termsBody(form) {
  const body = { name: form.name.trim() };
  if (form.discipline.trim()) body.discipline = form.discipline.trim();
  body.commitment = { sessions_per_week: Number(form.sessions), days: DAYS.map(([d]) => d).filter((d) => form.days.includes(d)) };
  body.update_cadence = form.cadence;
  body.exception_policy = form.policy.trim();
  return body;
}

// The server checks each of these too (clean_terms); this says so in plain words before anything is sent.
export function termsProblem(form) {
  if (!form.name.trim()) return "Name the program.";
  const sessions = Number(form.sessions);
  if (!/^\d+$/.test(String(form.sessions).trim()) || sessions < 1 || sessions > 14) {
    return "Sessions a week is a whole number from 1 to 14.";
  }
  if (!form.cadence) return "Choose how often written updates are sent.";
  if (!form.policy.trim()) return "Say what happens when a session is missed or cancelled.";
  return null;
}

// Every write carries a request id (training_events.request_id_of: 6 to 128 letters, digits, - or _). The server
// replays a repeat of the same id and body (create_request_id, request_log), so a resend never writes twice.
export const newRequestId = () => "tp-" + (globalThis.crypto?.randomUUID?.()
  || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`);

// An answer that doesn't say whether the write happened: none, a server error, a timeout (408), too many requests (429),
// or a lapsed sign-in (401), which says nothing about an earlier send of the same request (a Check Again after a lost
// answer): that one may have landed. Keeping the id is harmless when nothing did; the server applies it once.
export const uncertain = (err) => {
  const status = err?.response?.status;
  return !err?.response || status >= 500 || [401, 408, 429].includes(status);
};

export const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return typeof detail?.message === "string" ? detail.message : fallback;
};

// "Dec 24, 2026" in the reader's own time zone, for when earlier terms were replaced.
export const dateLabel = (at) => {
  const when = new Date(at);
  return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
};
