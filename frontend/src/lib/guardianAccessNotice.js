import { api } from "./api";

// Turning 18 (#1672): the words approved on 27 December 2026 (#2367, 8113098092). Shown before an adult rider with an
// active guardian link at this barn accepts a billing responsibility or a trainer agreement (accepting here settles
// only this barn's links), with the start date of what they accept, written as each screen already writes its dates.
// The words cover that one bill, and a parent/guardian who pays nothing here (rider_billing.guardian_stops). Both
// request models require a start date. Without one there is no line (8113345820): an undated sentence has no approved
// words, so this gives null and the screens render no note.
export function guardianAccessNoticeFor(startDate) {
  const base = "If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself";
  const oversight = "A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.";
  return startDate ? `${base} as of ${startDate}. ${oversight}` : null;
}

// A read that hasn't answered within this long counts as a failed one (the Care and Safety lead on #2367, 8143254977).
export const NOTICE_TIMEOUT_MS = 5000;

// The server says when the line is true of today's code: the switch is on, this login is such a rider, and accepting the
// item named (a responsibility's id, or an agreement and version) is the rider's own takeover. A failed read, or one that
// hasn't answered within NOTICE_TIMEOUT_MS, hides it: My Bills waits for it at most that long, and Trainer Agreements
// doesn't wait for it at all.
export async function readGuardianAccessNotice(requestConfig, item) {
  const params = item?.responsibilityId ? { responsibility_id: item.responsibilityId }
    : item?.agreementId ? { agreement_id: item.agreementId, version: item.version } : undefined;
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve(false), NOTICE_TIMEOUT_MS); });
  const read = Promise.resolve()
    .then(() => api.get("/billing/guardian-access-notice", { ...requestConfig, ...(params ? { params } : {}), timeout: NOTICE_TIMEOUT_MS }))
    .then((answer) => answer?.data?.show === true, () => false);
  try {
    return await Promise.race([read, late]);
  } finally {
    clearTimeout(timer);
  }
}
