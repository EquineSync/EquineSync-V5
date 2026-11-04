// The time zones a person picks from, for a barn or for themselves.
export const ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles", "America/Anchorage",
  "Pacific/Honolulu", "America/Puerto_Rico", "America/Toronto", "America/Winnipeg", "America/Regina", "America/Edmonton", "America/Vancouver", "America/Halifax",
  "America/St_Johns", "Europe/London", "Europe/Dublin", "Australia/Sydney", "Australia/Brisbane", "Australia/Perth", "Pacific/Auckland", "UTC"];

// The zone this browser reports, or null when it cannot say or names no real zone ("Etc/Unknown", or an offset like "GMT+05:30").
export const browserZone = () => {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return zone && zone !== "Etc/Unknown" && !zone.includes(":") ? zone : null;
  } catch {
    return null;
  }
};

// The list, with a saved zone that is not on it kept at the top so it can never be lost by opening a form.
export const zoneOptions = (current) => (!current || ZONES.includes(current) ? ZONES : [current, ...ZONES]);
