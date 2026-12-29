import { api } from "./api";

// Turning 18 (#1672): approved by the product owner on 25 December 2026, in the wording recorded on #2341 (8067059827).
// Shown before an adult rider with an active guardian link here accepts a billing responsibility or a trainer agreement.
// A guardian's access ends one barn at a time, so the line names this barn.
export const GUARDIAN_ACCESS_NOTICE = "If you accept, you'll be paying for yourself here. A guardian who pays nothing for you here will lose their guardian access at this barn.";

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
