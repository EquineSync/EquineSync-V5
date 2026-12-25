// The assistant's titles and button words are in Title Case, by the rule the menus follow
// (lib/roleNavigation.titleCase.test.js): a capital on each word, the small joining words lowercase unless first
// or last. Sentences (what a screen reader hears after a move) are not titles.
import * as names from "./assistantNames";

const SMALL_WORDS = new Set(["a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet", "as", "at", "by", "in",
  "of", "on", "per", "to", "via"]);
const bareWord = (word) => word.replace(/^[^\p{L}]+|[^\p{L}]+$/gu, "");
const firstLetter = (word) => (word.match(/\p{L}/u) || [""])[0];

const caseProblems = (label) => {
  const words = label.trim().split(/\s+/);
  return words.flatMap((word, index) => {
    if (!/\p{Ll}/u.test(word)) return [];
    const edge = index === 0 || index === words.length - 1;
    const small = SMALL_WORDS.has(bareWord(word).toLowerCase());
    if (small && !edge) return word === word.toLowerCase() ? [] : [`${label}: "${word}" stays lowercase`];
    const letter = firstLetter(word);
    return letter === letter.toUpperCase() ? [] : [`${label}: "${word}" needs a capital`];
  });
};

test("the check itself catches both mistakes", () => {
  expect(caseProblems("Report this answer")).toEqual(['Report this answer: "this" needs a capital',
    'Report this answer: "answer" needs a capital']);
  expect(caseProblems("Move To Left Side")).toEqual(['Move To Left Side: "To" stays lowercase']);
  expect(caseProblems("Move to Left Side")).toEqual([]);
});

test("every title and button label is in Title Case", () => {
  expect(names.TITLES).toEqual([names.OPEN_CHAT_LABEL, names.CHAT_TITLE, names.REPORT_ANSWER_LABEL,
    names.MOVE_TO_LEFT_LABEL, names.MOVE_TO_RIGHT_LABEL, names.ASK_LABEL, names.SEND_REPORT_LABEL, names.CANCEL_LABEL,
    names.CLOSE_CHAT_LABEL, names.CHOOSE_PLAN_LABEL, names.PERMISSION_TITLE, names.ALLOW_LABEL, names.NOT_NOW_LABEL,
    names.PRIVACY_POLICY_LABEL, names.WITHDRAW_LABEL, names.TRY_AGAIN_LABEL]);
  expect(names.TITLES.flatMap(caseProblems)).toEqual([]);
});

test("each name is set in this one file", () => {
  expect(names.ASSISTANT_NAME).toBe("Stead");
  expect(names.OPEN_CHAT_LABEL).toBe("Ask Stead");
  expect(names.CHAT_TITLE).toBe("Ask Stead");
  expect(names.REPORT_ANSWER_LABEL).toBe("Report This Answer");
  expect(names.MOVE_TO_LEFT_LABEL).toBe("Move to Left Side");
  expect(names.MOVE_TO_RIGHT_LABEL).toBe("Move to Right Side");
  expect(names.CHOOSE_PLAN_LABEL).toBe("Choose a Plan");
});
