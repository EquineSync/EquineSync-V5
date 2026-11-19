// Founder, 18 Nov 2026 ("Q4 warn"): a staff move of a lesson whose horse or rider has an active safety stop goes
// ahead, and the staff screen says so. The reply's safety_stop_warnings name which one, and whether its safety status
// could be read ({subject: "horse" | "rider", state: "stopped" | "unreadable"}); never the stop's reason.

const STOPPED = {
  horse: "its horse has an active safety stop",
  rider: "its rider has an active safety stop",
  both: "its horse and rider have active safety stops",
};
const UNREADABLE = {
  horse: "its horse's safety status couldn't be read",
  rider: "its rider's safety status couldn't be read",
  both: "its horse's and rider's safety status couldn't be read",
};

const which = (subjects) => (subjects.length > 1 ? "both" : subjects[0]);

export function stopWarningText(warnings) {
  const known = (Array.isArray(warnings) ? warnings : []).filter((w) => w && (w.subject === "horse" || w.subject === "rider"));
  const stopped = known.filter((w) => w.state === "stopped").map((w) => w.subject);
  const unreadable = known.filter((w) => w.state !== "stopped").map((w) => w.subject);
  if (!stopped.length && !unreadable.length) return null;
  const parts = [stopped.length && STOPPED[which(stopped)], unreadable.length && UNREADABLE[which(unreadable)]].filter(Boolean);
  const check = stopped.length && unreadable.length ? "Check both before the lesson."
    : stopped.length ? (stopped.length > 1 ? "Check the stops before the lesson." : "Check the stop before the lesson.")
      : unreadable.length > 1 ? "Check their records before the lesson." : "Check the record before the lesson.";
  return `Lesson moved, but ${parts.join(", and ")}. ${check}`;
}
