// The Safety stops card's words for a horse's or rider's own stop marks (lead, 19 Nov 2026, after #1575).
import { recordFlagLines, stoppedByRecord } from "./recordStopFlags";

test("each reason code has its own line, and unknown codes say nothing", () => {
  expect(recordFlagLines(["marked_stopped", "suitability_not_suitable", "status_unreadable", "made_up"])).toEqual([
    "Marked as stopped on its record.",
    "Its record's suitability is \"not suitable\".",
    "Its record's safety status can't be read.",
  ]);
  expect(recordFlagLines(["suitability_blocked", "suitability_safety_stop"])).toEqual([
    "Its record's suitability is \"blocked\".",
    "Its record's suitability is \"safety stop\".",
  ]);
  expect(recordFlagLines(undefined)).toEqual([]);
});

test("the badge counts marks a booking treats as a stop, not ones that only can't be read", () => {
  expect(stoppedByRecord([
    { subject_id: "h1", reasons: ["marked_stopped"] },
    { subject_id: "h2", reasons: ["suitability_blocked"] },
    { subject_id: "r1", reasons: ["status_unreadable"] },
    { subject_id: "r2", reasons: ["made_up"] },
  ])).toEqual(["h1", "h2"]);
  expect(stoppedByRecord(undefined)).toEqual([]);
});
