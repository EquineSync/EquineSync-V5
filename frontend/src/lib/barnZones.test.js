import { browserZone, canSetBarnClock, zoneOptions, ZONES } from "./barnZones";

afterEach(() => jest.restoreAllMocks());

test.each([["admin", "barn_a", true], ["barn_manager", "barn_a", true], ["barn_owner", "barn_a", true], ["barn_owner", "acct_owner_1", false], ["barn_manager", "acct_owner_1", false],
  ["admin", "acct_owner_1", false], ["trainer", "barn_a", false], ["parent", "barn_a", false]])("the barn clock for %s on %s: %p", (role, barn_id, allowed) => {
  expect(canSetBarnClock({ role, barn_id })).toBe(allowed);
});

test("a manager with a private workspace in a real barn keeps the clock, because the barn decides", () => {
  expect(canSetBarnClock({ role: "barn_manager", barn_id: "barn_a", workspace: "private" })).toBe(true);
});

test("a saved zone that is not on the list stays on it, first", () => {
  expect(zoneOptions("America/Boise")).toEqual(["America/Boise", ...ZONES]);
});

test.each([["America/Denver"], [""], [null], [undefined]])("%p needs nothing added to the list", (zone) => {
  expect(zoneOptions(zone)).toBe(ZONES);
});

test.each([["Etc/Unknown"], ["GMT+05:30"]])("%s is not a zone to offer", (timeZone) => {
  jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone }) });
  expect(browserZone()).toBeNull();
});

test("the browser's zone is read, and a browser that cannot say gives none", () => {
  jest.spyOn(Intl, "DateTimeFormat").mockReturnValue({ resolvedOptions: () => ({ timeZone: "America/Denver" }) });
  expect(browserZone()).toBe("America/Denver");
  Intl.DateTimeFormat.mockReturnValue({ resolvedOptions: () => ({}) });
  expect(browserZone()).toBeNull();
  Intl.DateTimeFormat.mockImplementation(() => { throw new Error("unavailable"); });
  expect(browserZone()).toBeNull();
});
