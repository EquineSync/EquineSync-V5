import { api } from "./api";

// Turning 18 (#1672): the words approved on 27 December 2026 (#2367, 8113098092). Shown before an adult rider with an
// active guardian link at this barn accepts a billing responsibility or a trainer agreement (accepting here settles
// only this barn's links), with the start date of what they accept, written as each screen already writes its dates.
// The words cover that one bill, and a parent/guardian who pays nothing here (rider_billing.guardian_stops). Both
// request models require a start date. Without one there is no line (8113345820): an undated sentence has no approved
// words, so this gives null and the screens render no note. Accepting never waits on it.
export function guardianAccessNoticeFor(startDate) {
  const base = "If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself";
  const oversight = "A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.";
  return startDate ? `${base} as of ${startDate}. ${oversight}` : null;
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
