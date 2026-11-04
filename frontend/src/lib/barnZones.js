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

// Who can set the barn's clock: barn management, in a real barn. A personal account id means no barn at all (a signup, or staff whose
// barn ended them), and saving would make a false barn. The workspace can't tell: a manager granted before #584 is "private" in a real barn.
export const canSetBarnClock = (user) => ["admin", "barn_owner", "barn_manager"].includes(user?.role) && !String(user?.barn_id || "").startsWith("acct_owner_");

// The list, with a saved zone that is not on it kept at the top so it can never be lost by opening a form.
export const zoneOptions = (current) => (!current || ZONES.includes(current) ? ZONES : [current, ...ZONES]);
