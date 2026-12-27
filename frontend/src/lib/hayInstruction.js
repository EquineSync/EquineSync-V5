// FF-08-R001/R003: the words a versioned hay instruction is shown in, the same on the Feed tab and on Today.
// Days and times are the barn's, in the zone the instruction keeps, never the viewer's clock.

const DAY = { weekday: "short", month: "short", day: "numeric" };

export const instructionDay = (instant, zone, { last = false } = {}) => {
  const date = new Date(instant);
  if (!instant || Number.isNaN(date.valueOf())) return "an unknown day";
  // An instruction runs up to, not including, its end: the day it ends on is the day before that midnight.
  const shown = last ? new Date(date.valueOf() - 1) : date;
  try { return shown.toLocaleDateString("en-US", { ...DAY, timeZone: zone || undefined }); }
  catch { return shown.toLocaleDateString("en-US", DAY); }
};

export const clockText = (hhmm) => {
  const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(String(hhmm || ""));
  if (!match) return "a time not recorded";
  const hour = Number(match[1]);
  return `${hour % 12 || 12}:${match[2]} ${hour < 12 ? "AM" : "PM"}`;
};

// The meal's schedule in words, for a meal a versioned instruction holds: before it starts it is not today's meal,
// and once it ends nothing feeds it. Null for any other meal, which keeps its On or Off.
export const heldMealStatus = (meal) => {
  const shown = meal?.care_instruction;
  if (!meal?.care_assignment_held || !shown) return null;
  if (shown.state === "scheduled") return { tone: "info", text: `Starts ${instructionDay(shown.effective_from, shown.zone)}` };
  if (shown.state === "ended") return { tone: "neutral", text: `Ended ${instructionDay(shown.effective_until, shown.zone, { last: true })}` };
  if (!meal.on_schedule) return { tone: "neutral", text: `No feedings planned after ${instructionDay(shown.planned_until, shown.zone, { last: true })}` };
  return { tone: "success", text: `On until ${instructionDay(shown.effective_until, shown.zone, { last: true })}` };
};
