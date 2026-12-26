import { api } from "./api";

// Turning 18 (#1672): the product owner's wording of 26 December 2026. Shown before an adult rider with an active
// guardian link at this barn accepts a billing responsibility or a trainer agreement (accepting here settles only this
// barn's links), with the start date of what they accept, written as each screen already writes its dates. With no
// start date, the first sentence ends without one. The second names no barn, and only a guardian who pays nothing
// (rider_billing.guardian_stops).
export function guardianAccessNoticeFor(startDate) {
  const base = "If you accept, you affirm financial independence from your parent/guardian, and you will be solely responsible for all billing matters";
  const oversight = "A parent/guardian who pays nothing for you will no longer oversee your account.";
  return startDate ? `${base} as of ${startDate}. ${oversight}` : `${base}. ${oversight}`;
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
