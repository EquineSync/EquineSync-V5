// FF-10-R007 slice 2: the limit lines a step shows and what a completion carries.
jest.mock("../components/CareWatch", () => ({
  restrictionText: (r) => (r.turnout === "hand_walk" ? `hand walk ${r.hand_walk_minutes} min/day` : r.turnout),
}));
import { limitLines, minutesProblem, observationPayload, reasonText, shownVersion } from "./rehabLimits";

const current = {
  task: { minutes: 10, surface: "arena", notes: "Walk only" },
  stall_rest: [{ horse_id: "h1", order_id: "sro1", version: 2, restrictions: { turnout: "hand_walk", hand_walk_minutes: 15 } }],
};

test("a session shows its own limits and each order's restrictions", () => {
  expect(limitLines(current, { h1: { name: "Comet" } })).toEqual([
    { key: "task", text: "Session limits: up to 10 min · on arena", notes: "Walk only" },
    { key: "sro1", text: "Stall rest (Comet): hand walk 15 min/day", notes: "" },
  ]);
  expect(limitLines(undefined)).toEqual([]);   // the lane off: nothing
});

test("the version shown is always per order, never one number", () => {
  expect(shownVersion(current)).toEqual({ sro1: 2 });
  expect(shownVersion({ task: { minutes: 5 }, stall_rest: [] })).toBeNull();
  expect(shownVersion({ stall_rest: [{ order_id: "a", version: 1 }, { order_id: "b", version: 3 }] })).toEqual({ a: 1, b: 3 });
});

test("a completion carries what was observed, leaving out empty fields", () => {
  expect(observationPayload(current, { minutes: " 25 ", surface: " Field ", notes: "" }))
    .toEqual({ observed: { minutes: 25, surface: "Field" }, limits_version: { sro1: 2 } });
  expect(observationPayload({ task: { minutes: 5 } }, { minutes: "abc", surface: "", notes: "Lame" }))
    .toEqual({ observed: { notes: "Lame" } });
});

test("each reason reads in plain words", () => {
  expect(reasonText("minutes_over_stall_rest_limit")).toBe("More minutes than stall rest allows");
  expect(reasonText("something_new")).toBe("Over its limits");
});

test("only blank or a plain number of minutes can be recorded", () => {
  for (const ok of ["", " ", "25", "12.5", "1,5", " 7 "]) expect(minutesProblem(ok)).toBe("");
  for (const bad of ["25 min", "-5", "1,5,0", "abc", "1e3"]) expect(minutesProblem(bad)).not.toBe("");
  expect(observationPayload({}, { minutes: "1,5" }).observed).toEqual({ minutes: 1.5 });
  expect(observationPayload({}, { minutes: "-5" }).observed).toEqual({});
});
