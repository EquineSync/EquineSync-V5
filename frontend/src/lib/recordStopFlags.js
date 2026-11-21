// A horse's or rider's own record can stop a booking: marked as stopped, a stopping suitability, or marks that can't be
// read (GET /safety-stops/record-flags, lead 19 Nov 2026 after #1575). No screen sets these; the Safety stops card shows
// them with their own words, so a staff move's "Check the stop" has something to point at.

const WORDS = {
  marked_stopped: "Marked as stopped on its record.",
  suitability_blocked: "Its record's suitability is “blocked”.",
  suitability_not_suitable: "Its record's suitability is “not suitable”.",
  suitability_safety_stop: "Its record's suitability is “safety stop”.",
  status_unreadable: "Its record's safety status can't be read.",
};

// Nothing in the app clears these marks (no route or screen writes them), so the note points to support, not a place
// that doesn't exist (lead, 19 Nov). The card links "EquineSync support" to /support.
export const RECORD_FLAGS_NOTE = "Set on the record itself, not raised as a stop here. A booking refuses them and a "
  + "staff move warns. They can't be cleared in the app;";
export const RECORD_FLAGS_SUPPORT = "EquineSync support";
export const RECORD_FLAGS_SUPPORT_TAIL = "can clear one.";
export const RECORD_FLAGS_TRUNCATED = "Only the first 200 horses and the first 200 riders are shown.";
// When the read fails, the card never says "No active safety stops" (CodeRabbit on #1576).
export const RECORD_FLAGS_FAILED = "Horses and riders marked as stopped on their own record couldn't be loaded.";

export function recordFlagLines(reasons) {
  return (Array.isArray(reasons) ? reasons : []).map((code) => WORDS[code]).filter(Boolean);
}

// Marks a booking treats as a stop (not ones that only can't be read): the lesson row's "safety stop" badge counts these.
export function stoppedByRecord(flags) {
  return (Array.isArray(flags) ? flags : [])
    .filter((flag) => (flag?.reasons || []).some((code) => code !== "status_unreadable" && WORDS[code]))
    .map((flag) => flag.subject_id);
}
