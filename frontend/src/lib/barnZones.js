// The time zones a person picks from, for a barn or for themselves.
export const ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles", "America/Anchorage",
  "Pacific/Honolulu", "America/Toronto", "America/Vancouver", "Europe/London", "Europe/Dublin", "Australia/Sydney", "UTC"];

// The zone this browser reports, or null when it cannot say.
export const browserZone = () => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
};

// The list, with a saved zone that is not on it kept at the top so it can never be lost by opening a form.
export const zoneOptions = (current) => (!current || ZONES.includes(current) ? ZONES : [current, ...ZONES]);
