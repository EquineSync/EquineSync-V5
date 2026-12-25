import { api } from "./api";

// Turning 18 (#1672): approved by the product owner on 25 December 2026 (#2307, 8055807356). Shown before an adult
// rider with an active guardian link here accepts a billing responsibility or a trainer agreement.
export const GUARDIAN_ACCESS_NOTICE = "If you accept, you'll be paying for yourself here. A guardian who pays nothing for you will lose their guardian access to your account.";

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
