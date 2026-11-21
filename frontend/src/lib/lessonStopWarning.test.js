// The staff screen's words for a lesson moved while its horse or rider has a safety stop (founder 18 Nov 2026, "Q4 warn").
import { stopWarningText } from "./lessonStopWarning";

const stopped = (subject) => ({ subject, state: "stopped" });
const unreadable = (subject) => ({ subject, state: "unreadable" });

test.each([
  [[stopped("horse")], "Lesson moved, but its horse has an active safety stop. Check the stop before the lesson."],
  [[stopped("rider")], "Lesson moved, but its rider has an active safety stop. Check the stop before the lesson."],
  [[stopped("horse"), stopped("rider")],
    "Lesson moved, but its horse and rider have active safety stops. Check the stops before the lesson."],
  [[unreadable("horse")], "Lesson moved, but its horse's safety status couldn't be read. Check the record before the lesson."],
  [[unreadable("horse"), unreadable("rider")],
    "Lesson moved, but its horse's and rider's safety status couldn't be read. Check their records before the lesson."],
  [[stopped("horse"), unreadable("rider")],
    "Lesson moved, but its horse has an active safety stop, and its rider's safety status couldn't be read. Check both before the lesson."],
])("%j", (warnings, words) => {
  expect(stopWarningText(warnings)).toBe(words);
});

test("nothing to say for no warnings, a missing list or an unknown subject", () => {
  expect(stopWarningText(undefined)).toBeNull();
  expect(stopWarningText([])).toBeNull();
  expect(stopWarningText([{ subject: "arena", state: "stopped" }, null])).toBeNull();
  expect(stopWarningText([{ subject: "horse" }, { subject: "rider", state: "lifted" }])).toBeNull();
});

test("a subject listed twice is still one subject", () => {
  expect(stopWarningText([stopped("horse"), stopped("horse")]))
    .toBe("Lesson moved, but its horse has an active safety stop. Check the stop before the lesson.");
});
