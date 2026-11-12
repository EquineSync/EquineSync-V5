import { visitBy } from "./visitAttribution";

test("names who made a visit and their practice, or says plainly that it wasn't recorded", () => {
  expect(visitBy({ provider_name: "Old", attribution: { name: "Dr Rowe", practice: "Hill Vets" } })).toBe("Dr Rowe · Hill Vets");
  expect(visitBy({ provider_name: "Old", attribution: { name: null, practice: "Hill Vets" } })).toBe("Provider not recorded · Hill Vets");
  expect(visitBy({ provider_name: "Old", attribution: { name: "Dr Rowe", practice: null } })).toBe("Dr Rowe · Practice not recorded");
  expect(visitBy({ provider_name: "Old" })).toBe("Old");                     // switch off: as before
  expect(visitBy({})).toBeNull();
});
