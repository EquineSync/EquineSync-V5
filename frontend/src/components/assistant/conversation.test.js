// The conversation the open chat sends (conversation.js): the earlier turns that go with a question, a report's body,
// and the links under an answer. The caps and the page roles are checked against the server's and the app's own files.
import fs from "fs";
import path from "path";
import {
  earlierFor, HORSE_PAGE_ROLES, LESSONS_PAGE_ROLES, MAX_EARLIER_CHARS, MAX_EARLIER_TURNS, MAX_QUESTION_CHARS,
  REPORT_MAX_NOTE_CHARS, REPORT_MAX_TURN_CHARS, reportFor, sourceLinks,
} from "./conversation";

const ROOT = path.resolve(__dirname, "../../../..");
const ROUTE = fs.readFileSync(path.join(ROOT, "backend/routes/assistant_chat.py"), "utf8");
const APP = fs.readFileSync(path.resolve(__dirname, "../../App.js"), "utf8");

const serverCap = (name) => {
  const found = ROUTE.match(new RegExp(`^${name} = (.+)$`, "m"));
  if (!found) throw new Error(`${name} is not in routes/assistant_chat.py`);
  return found[1].trim();
};

test("the caps are the server's", () => {
  expect(Number(serverCap("MAX_QUESTION_CHARS"))).toBe(MAX_QUESTION_CHARS);
  expect(Number(serverCap("MAX_EARLIER_TURNS"))).toBe(MAX_EARLIER_TURNS);
  expect(Number(serverCap("MAX_EARLIER_CHARS"))).toBe(MAX_EARLIER_CHARS);
  expect(serverCap("REPORT_MAX_TURN_CHARS")).toBe("MAX_EARLIER_CHARS");
  expect(REPORT_MAX_TURN_CHARS).toBe(MAX_EARLIER_CHARS);
  expect(Number(serverCap("REPORT_MAX_NOTE_CHARS"))).toBe(REPORT_MAX_NOTE_CHARS);
  // A report is the turns sent with a question, the question and the answer: within the server's caps on turns and size.
  expect(serverCap("REPORT_MAX_TURNS")).toBe("MAX_EARLIER_TURNS + 1");
  expect(serverCap("REPORT_MAX_CHARS")).toBe("MAX_EARLIER_CHARS + MAX_QUESTION_CHARS + REPORT_MAX_TURN_CHARS");
});

test("the page roles are App.js's own for those routes", () => {
  const roles = (group) => {
    const found = APP.match(new RegExp(`\\n  ${group}: \\[([^\\]]+)\\]`));
    if (!found) throw new Error(`${group} is not in App.js`);
    return [...found[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
  };
  expect(APP).toContain('<Route path="/horses/:id" element={permit(<HorseProfile />, BN17D_DIRECT_ROUTE_ROLES.horseDirectory)} />');
  expect(APP).toContain('<Route path="/lessons" element={permit(<Lessons />, BN17D_DIRECT_ROUTE_ROLES.trainingWorkflow)} />');
  expect([...HORSE_PAGE_ROLES]).toEqual(roles("horseDirectory"));
  expect([...LESSONS_PAGE_ROLES]).toEqual(roles("trainingWorkflow"));
});

const turn = (role, text) => ({ role, text, id: `${role}-${text.length}`, sources: [] });

describe("earlierFor", () => {
  test("nothing before the first question", () => {
    expect(earlierFor([])).toEqual([]);
  });

  test("every turn, oldest first, with only role and text", () => {
    const turns = [turn("user", "When is Daisy fed?"), turn("assistant", "At 7.")];
    expect(earlierFor(turns)).toEqual([{ role: "user", text: "When is Daisy fed?" }, { role: "assistant", text: "At 7." }]);
  });

  test("the newest turns that fit the count, starting with a question", () => {
    const turns = Array.from({ length: 14 }, (_, i) => turn(i % 2 ? "assistant" : "user", `t${i}`));
    const sent = earlierFor(turns);
    expect(sent.length).toBeLessThanOrEqual(MAX_EARLIER_TURNS);
    expect(sent[0].role).toBe("user");
    expect(sent.at(-1)).toEqual({ role: "assistant", text: "t13" });
    expect(sent.map((t) => t.text)).toEqual(["t4", "t5", "t6", "t7", "t8", "t9", "t10", "t11", "t12", "t13"]);
  });

  test("the newest turns that fit the size, and nothing from before a turn too long to fit", () => {
    // end and third fit, then the long answer; the question before it does not, and an answer cannot start the turns
    // sent, so the long answer goes too.
    const long = "x".repeat(MAX_EARLIER_CHARS - 10);
    const turns = [turn("user", "first"), turn("assistant", "short"), turn("user", "second"), turn("assistant", long),
      turn("user", "third"), turn("assistant", "end")];
    const sent = earlierFor(turns);
    expect(sent.reduce((n, t) => n + t.text.length, 0)).toBeLessThanOrEqual(MAX_EARLIER_CHARS);
    expect(sent.map((t) => t.text)).toEqual(["third", "end"]);
  });

  test("an answer longer than the cap on its own sends nothing before the next question", () => {
    const turns = [turn("user", "q"), turn("assistant", "y".repeat(MAX_EARLIER_CHARS + 1))];
    expect(earlierFor(turns)).toEqual([]);
  });
});

describe("reportFor", () => {
  const sent = [{ role: "user", text: "When is Daisy fed?" }, { role: "assistant", text: "At 7." },
    { role: "user", text: "And Maple?" }];

  test("the turns sent with the question, the question and the answer", () => {
    expect(reportFor({ sent, answer: "At 8." })).toEqual({ conversation: sent, answer: "At 8." });
  });

  test("a note is trimmed and capped, and an empty one is left out", () => {
    expect(reportFor({ sent, answer: "At 8.", note: "  It is 9.  " }).note).toBe("It is 9.");
    expect(reportFor({ sent, answer: "At 8.", note: "   " })).not.toHaveProperty("note");
    expect(reportFor({ sent, answer: "At 8.", note: "n".repeat(REPORT_MAX_NOTE_CHARS + 50) }).note)
      .toHaveLength(REPORT_MAX_NOTE_CHARS);
  });

  test("an answer past the server's cap for one turn is cut at the cap", () => {
    expect(reportFor({ sent, answer: "a".repeat(REPORT_MAX_TURN_CHARS + 5) }).answer).toHaveLength(REPORT_MAX_TURN_CHARS);
  });
});

describe("sourceLinks", () => {
  const sources = [
    { tool: "horse_feed", arguments: { horse_id: "h-1" } },
    { tool: "lessons_on_day", arguments: { day: "2026-12-20" } },
    { tool: "a_later_tool", arguments: {} },
  ];

  test("staff who may open the pages get links", () => {
    expect(sourceLinks(sources, "barn_manager")).toEqual([
      { key: "horse_feed:h-1", label: "A horse's feed plan", to: "/horses/h-1?tab=feed" },
      { key: "lessons_on_day:2026-12-20", label: "Lessons on Dec 20, 2026", to: "/lessons" },
    ]);
  });

  test("anyone else sees what was read, with no link", () => {
    for (const role of ["horse_owner", "parent", "rider", undefined]) {
      expect(sourceLinks(sources, role).map((link) => link.to)).toEqual([null, null]);
    }
    expect(sourceLinks(sources, "groom").map((link) => link.to)).toEqual(["/horses/h-1?tab=feed", null]);
  });

  test("only an id in the server's own pattern is linked", () => {
    expect(sourceLinks([{ tool: "horse_feed", arguments: { horse_id: "h_1-B" } }], "admin")[0].to).toBe("/horses/h_1-B?tab=feed");
    for (const id of ["a/b?c", "..", "h 1", "x".repeat(65)]) {
      expect(sourceLinks([{ tool: "horse_feed", arguments: { horse_id: id } }], "admin")[0]).toMatchObject({
        label: "A horse's feed plan", to: null,
      });
    }
  });

  test("a source listed twice shows once", () => {
    const twice = [{ tool: "horse_feed", arguments: { horse_id: "h-1" } }, { tool: "horse_feed", arguments: { horse_id: "h-1" } },
      { tool: "lessons_on_day", arguments: { day: "2026-12-20" } }, { tool: "lessons_on_day", arguments: { day: "2026-12-20" } }];
    expect(sourceLinks(twice, "admin").map((link) => link.key)).toEqual(["horse_feed:h-1", "lessons_on_day:2026-12-20"]);
  });

  test("anything that is not a source is left out", () => {
    expect(sourceLinks(null, "admin")).toEqual([]);
    expect(sourceLinks([null, { tool: "horse_feed", arguments: {} }, { tool: "lessons_on_day" }], "admin"))
      .toEqual([{ key: "lessons_on_day:", label: "Lessons", to: "/lessons" }]);
  });
});
