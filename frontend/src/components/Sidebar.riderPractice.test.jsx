// FF-16-R002/R006: Practice lists sits beside Training Sessions for the people who keep them, only where the switch is on.
import { RIDER_PRACTICE_ITEM, RIDER_PRACTICE_ROLES, withRiderPractice } from "./Sidebar";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

const sections = [{ label: "Horses", items: [{ to: "/horses" }] }, { label: "Program", items: [{ to: "/training" }, { to: "/lessons" }] }];

test("goes straight after Training Sessions, once, and only when available", () => {
  const shown = withRiderPractice(sections, true);
  expect(shown[1].items.map((i) => i.to)).toEqual(["/training", "/rider-practice", "/lessons"]);
  expect(withRiderPractice(shown, true)).toBe(shown);
  expect(withRiderPractice(sections, false)).toBe(sections);
  expect(withRiderPractice(sections, null)).toBe(sections);
  expect(withRiderPractice([sections[0]], true)).toEqual([sections[0]]);
  expect(RIDER_PRACTICE_ITEM).toEqual({ to: "/rider-practice", label: "Practice lists", icon: "clipboard" });
});

test("is for the roles that can keep a list", () => {
  expect(RIDER_PRACTICE_ROLES).toEqual(["admin", "barn_manager", "trainer"]);
});
