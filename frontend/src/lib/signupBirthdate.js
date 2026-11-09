// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): the words and the next step a refused self sign-up
// shows. The server sends the same (core/signup_birthdate.py; a backend test pins them equal) and enforces the rule;
// the sign-up page also says it as soon as the date is entered, so nobody fills in a profile to be refused at the end.
export const TEEN_REFUSAL = "You need to be 18 or over to sign up yourself. A parent or guardian signs up first and adds you; your barn then sets up your own login.";
export const CHILD_REFUSAL = "You need to be 18 or over to sign up yourself. A parent or guardian signs up and adds you to their account.";
export const GUARDIAN_SIGNUP = { label: "A parent or guardian can sign up here", path: "/signup?profile_type=parent_guardian_of_rider&role=parent" };

// Whole years on `today` for a YYYY-MM-DD date, or null when it is not a real past date.
export function ageInYears(value, today = new Date()) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || "").trim());
  if (!m) return null;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const born = new Date(y, mo - 1, d);
  if (born.getFullYear() !== y || born.getMonth() !== mo - 1 || born.getDate() !== d || born > today) return null;
  let age = today.getFullYear() - y;
  if (today.getMonth() < mo - 1 || (today.getMonth() === mo - 1 && today.getDate() < d)) age -= 1;
  return age;
}

// The refusal for a date, or null when the date allows a self sign-up (or is not a date yet).
export function selfSignupRefusal(value, today = new Date()) {
  const age = ageInYears(value, today);
  if (age === null || age >= 18) return null;
  return age < 13 ? CHILD_REFUSAL : TEEN_REFUSAL;
}
