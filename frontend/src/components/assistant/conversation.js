// The in-app AI assistant's conversation, as the open chat holds it: pure, no reads, no storage.
//
// Nothing of a conversation is kept anywhere but the open chat's memory. Each question goes with the turns before it
// (as many as fit the server's caps, newest first), so a follow-up question works; a report sends the turns that went
// with the reported answer's question, that question and the answer (backend routes/assistant_chat.py).

// The server's caps (backend routes/assistant_chat.py; conversation.test.js reads that file and checks each value).
export const MAX_QUESTION_CHARS = 2000;
export const MAX_EARLIER_TURNS = 10;
export const MAX_EARLIER_CHARS = 16000;
export const REPORT_MAX_TURN_CHARS = MAX_EARLIER_CHARS;
export const REPORT_MAX_NOTE_CHARS = 1000;

// The turns to send with a question: the newest of ``turns`` that fit within MAX_EARLIER_TURNS and MAX_EARLIER_CHARS
// together, oldest first, starting with a question (the server refuses earlier turns that start with an answer).
// A turn too long to fit ends the walk back: nothing before it goes, so the turns sent are always unbroken.
export function earlierFor(turns) {
  const kept = [];
  let chars = 0;
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const { role, text } = turns[i];
    if (kept.length >= MAX_EARLIER_TURNS || chars + text.length > MAX_EARLIER_CHARS) break;
    kept.unshift({ role, text });
    chars += text.length;
  }
  while (kept.length && kept[0].role !== "user") kept.shift();
  return kept;
}

// A report's body, from what was sent with the reported answer's question (``sent``: the earlier turns and the
// question) and the answer. An answer past the server's cap for one turn is cut at that cap: the report is the
// reporter's copy, and its start is what a person reads first.
export function reportFor({ sent, answer, note }) {
  const body = { conversation: sent.map(({ role, text }) => ({ role, text })), answer: answer.slice(0, REPORT_MAX_TURN_CHARS) };
  const words = (note || "").trim().slice(0, REPORT_MAX_NOTE_CHARS);
  if (words) body.note = words;
  return body;
}

// The roles that may open each page an answer's sources link to. They are App.js's own lists for those routes
// (BN17D_DIRECT_ROUTE_ROLES.horseDirectory for /horses/:id, .trainingWorkflow for /lessons); conversation.test.js
// reads App.js and checks they are the same. Anyone else sees what was read, with no link.
export const HORSE_PAGE_ROLES = Object.freeze(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]);
export const LESSONS_PAGE_ROLES = Object.freeze(["admin", "barn_owner", "barn_manager", "trainer"]);

const DAY = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
// The server's own pattern for a tool's id (backend core/assistant/tools.ID): an id outside it is not linked.
const ID = /^[A-Za-z0-9_-]{1,64}$/;

function dayWords(day) {
  if (!DAY.test(day || "")) return "";
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

// What an answer was read from (backend core/assistant/chat.py: each source is the tool that ran and its arguments),
// as words and, where the person may open it, a link. A tool this screen does not know is left out, and a source
// listed twice shows once (the server lists each once already).
export function sourceLinks(sources, role) {
  const out = [];
  const push = (link) => { if (!out.some((seen) => seen.key === link.key)) out.push(link); };
  for (const source of Array.isArray(sources) ? sources : []) {
    const args = (source && source.arguments) || {};
    if (source?.tool === "horse_feed" && typeof args.horse_id === "string" && args.horse_id) {
      const linkable = ID.test(args.horse_id) && HORSE_PAGE_ROLES.includes(role);
      push({
        key: `horse_feed:${args.horse_id}`,
        label: "A horse's feed plan",
        to: linkable ? `/horses/${encodeURIComponent(args.horse_id)}?tab=feed` : null,
      });
    } else if (source?.tool === "lessons_on_day") {
      const day = dayWords(args.day);
      push({
        key: `lessons_on_day:${args.day || ""}`,
        label: day ? `Lessons on ${day}` : "Lessons",
        to: LESSONS_PAGE_ROLES.includes(role) ? "/lessons" : null,
      });
    }
  }
  return out;
}
