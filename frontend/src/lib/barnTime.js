// A lesson happens at the barn, so family screens show the barn's time and name the zone ("10:00 AM MT").
// The name matters as much as the hour: a barn left on a default zone reads as that zone, not as a wrong time.
export const LESSON_TIME = { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" };

export const barnTime = (value, zone, format = LESSON_TIME, missing = "Time to be confirmed") => {
  const date = new Date(value);
  const dateAlone = typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value.trim()); // not a time, so show none
  if (!value || dateAlone || Number.isNaN(date.valueOf())) return missing;
  for (const timeZoneName of ["shortGeneric", "short"]) { // an older browser may not know shortGeneric
    try {
      return date.toLocaleString([], { ...format, timeZone: zone || undefined, timeZoneName });
    } catch {
      // try the next name, then the viewer's own clock
    }
  }
  return date.toLocaleString([], { ...format, timeZoneName: "short" });
};

// A moment's calendar date in the barn's zone, as YYYY-MM-DD (null when it cannot be read): what "today" means at the
// barn, never on the viewer's clock (FF-01-R003).
export const barnDate = (value, zone) => {
  const date = new Date(value);
  // No zone, no barn date: never the viewer's own calendar in its place.
  if (!value || !zone || Number.isNaN(date.valueOf())) return null;
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
  } catch {
    return null;
  }
};
