import { guardianAccessNoticeFor, NOTICE_TIMEOUT_MS, readGuardianAccessNotice } from "./guardianAccessNotice";
import { api } from "./api";

jest.mock("./api", () => ({ api: { get: jest.fn() } }));
const NOTICE = "/billing/guardian-access-notice";

// The words approved on 27 December 2026 (#2367, 8113098092), with the start date of the item being accepted. The
// oversight sentence holds for a parent/guardian who pays nothing here, at this barn, as rider_billing.guardian_stops
// decides there. Without a start date there is no line (8113345820): both request models require one, and an undated
// sentence has no approved words.
test("the line carries the start date of what is being accepted", () => {
  expect(guardianAccessNoticeFor("2027-01-01")).toBe(
    "If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself as of 2027-01-01. A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.");
});

test("with no start date there is no line", () => {
  expect(guardianAccessNoticeFor("")).toBeNull();
  expect(guardianAccessNoticeFor(undefined)).toBeNull();
  expect(guardianAccessNoticeFor(null)).toBeNull();
});

// The read names the item being accepted, so the server answers for that item (the Care and Safety lead, 8143254977).
test("the read names a responsibility, or an agreement and its version", async () => {
  api.get.mockResolvedValue({ data: { show: true } });
  await expect(readGuardianAccessNotice({ _expectedUser: "u" }, { responsibilityId: "r1" })).resolves.toBe(true);
  expect(api.get).toHaveBeenLastCalledWith(NOTICE, expect.objectContaining({
    _expectedUser: "u", params: { responsibility_id: "r1" }, timeout: NOTICE_TIMEOUT_MS }));
  await readGuardianAccessNotice({}, { agreementId: "ag", version: 2 });
  expect(api.get).toHaveBeenLastCalledWith(NOTICE, expect.objectContaining({ params: { agreement_id: "ag", version: 2 } }));
});

// A read that hasn't answered in time counts as a failed one: no line, and nothing waits on it any longer.
test("a read that hasn't answered within the timeout counts as a failed read", async () => {
  jest.useFakeTimers();
  try {
    api.get.mockImplementation(() => new Promise(() => {}));
    const read = readGuardianAccessNotice({}, { responsibilityId: "r1" });
    jest.advanceTimersByTime(NOTICE_TIMEOUT_MS);
    await expect(read).resolves.toBe(false);
  } finally {
    jest.useRealTimers();
  }
});

test("a malformed answer counts as a failed read", async () => {
  api.get.mockResolvedValue(undefined);
  await expect(readGuardianAccessNotice({}, { responsibilityId: "r1" })).resolves.toBe(false);
});

test("a read that answers in time leaves no timer running", async () => {
  jest.useFakeTimers();
  try {
    api.get.mockResolvedValue({ data: { show: true } });
    await expect(readGuardianAccessNotice({}, { responsibilityId: "r1" })).resolves.toBe(true);
    expect(jest.getTimerCount()).toBe(0);
  } finally {
    jest.useRealTimers();
  }
});
