import { api } from "./api";

// Turning 18 (#1672): the product owner's wording of 26 December 2026. Shown before an adult rider whose profile has an
// active guardian link accepts a billing responsibility or a trainer agreement, with the start date of what they accept
// (written as each screen already writes its dates). With no start date, the sentence ends without one.
export function guardianAccessNoticeFor(startDate) {
  const base = "If you accept, you affirm financial independence from your parent/guardian, and you will be solely responsible for all billing matters";
  return startDate ? `${base} as of ${startDate}.` : `${base}.`;
}

// The server says when the line is true of today's code (the switch is on, and this login is such a rider).
// A failed read hides it; accepting never waits on it.
export async function readGuardianAccessNotice(requestConfig) {
  try {
    const { data } = await api.get("/billing/guardian-access-notice", requestConfig);
    return data?.show === true;
  } catch {
    return false;
  }
}
