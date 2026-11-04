import { browserZone, zoneOptions, ZONES } from "./barnZones";

afterEach(() => jest.restoreAllMocks());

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
