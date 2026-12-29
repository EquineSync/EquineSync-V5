// Who sees billing (FD-2026-10-02-41). Mirrors backend/core/billing_access.py:
// a payer is a horse owner or a parent; an account whose holder is a minor
// sees no billing surface, whatever its role. The server enforces it; this
// only decides what to draw.
export const PAYER_ROLES = ["horse_owner", "parent"];

export const isMinorAccount = (user) => {
  const status = user?.minor_status;
  if (status !== undefined && status !== null) {
    if (typeof status !== "string") return true;
    const normalized = status.trim().toLowerCase();
    if (normalized && normalized !== "adult") return true;
  }
  const birthdate = user?.birthdate;
  // Unrecorded age retains the existing legacy policy. Provided invalid data
  // must not grant access, and an adult label cannot override a minor birthdate.
  if (birthdate === undefined || birthdate === null) return false;
  if (typeof birthdate !== "string") return true;
  const date = birthdate.trim();
  if (!date) return false;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return true;
  const [year, month, day] = date.split("-").map(Number);
  const leapYear = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const monthDays = [31, leapYear ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > monthDays[month - 1]) return true;
  const now = new Date();
  const birthdayPending = now.getUTCMonth() + 1 < month ||
    (now.getUTCMonth() + 1 === month && now.getUTCDate() < day);
  return now.getUTCFullYear() - year - Number(birthdayPending) < 18;
};
// A rider account with no age of its own on record (mirrors backend routes/adulthood.rider_age_missing). Riders are
// the one role that reaches My Membership and can be a minor, so an unrecorded age is not read as adult there: no link,
// no card, and the server refuses first. FF-02-R005: judged on the person's own role, which /auth/me names on the home
// entry of `barns` (served when they have more than one barn), not on the role of the barn they stand in.
const ownRole = (user) => (Array.isArray(user?.barns) && user.barns.find((barn) => barn?.home)?.role) || user?.role;
export const riderAgeUnknown = (user) =>
  String(ownRole(user) || "").toLowerCase() === "rider" && !user?.minor_status && !user?.birthdate;
export const isBillingPayer = (user) => !isMinorAccount(user) && (user?.billing_capabilities ? user.billing_capabilities.my_bills === true : PAYER_ROLES.includes(user?.role));
