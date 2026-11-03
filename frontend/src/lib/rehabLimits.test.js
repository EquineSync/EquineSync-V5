// FF-10-R007 slice 2: the limit lines a step shows and what a completion carries.
jest.mock("../components/CareWatch", () => ({
  restrictionText: (r) => (r.turnout === "hand_walk" ? `hand walk ${r.hand_walk_minutes} min/day` : r.turnout),
}));
import { limitLines, observationPayload, reasonText, shownVersion } from "./rehabLimits";

const current = {
  task: { minutes: 10, surface: "arena", notes: "Walk only" },
  stall_rest: [{ horse_id: "h1", order_id: "sro1", version: 2, restrictions: { turnout: "hand_walk", hand_walk_minutes: 15 } }],
};

test("a step shows its own limits and each order's restrictions with their version", () => {
  expect(limitLines(current, { h1: { name: "Comet" } })).toEqual([
    { key: "task", text: "Step limits: up to 10 min · on arena", notes: "Walk only" },
    { key: "sro1", text: "Stall rest (Comet): hand walk 15 min/day · version 2", notes: "" },
  ]);
  expect(limitLines(undefined)).toEqual([]);   // the lane off: nothing
});

test("the version shown is one number for one order and a map for several", () => {
  expect(shownVersion(current)).toBe(2);
  expect(shownVersion({ task: { minutes: 5 }, stall_rest: [] })).toBeNull();
  expect(shownVersion({ stall_rest: [{ order_id: "a", version: 1 }, { order_id: "b", version: 3 }] })).toEqual({ a: 1, b: 3 });
});

test("a completion carries what was observed, leaving out empty fields", () => {
  expect(observationPayload(current, { minutes: " 25 ", surface: " Field ", notes: "" }))
    .toEqual({ observed: { minutes: 25, surface: "Field" }, limits_version: 2 });
  expect(observationPayload({ task: { minutes: 5 } }, { minutes: "abc", surface: "", notes: "Lame" }))
    .toEqual({ observed: { notes: "Lame" } });
});

test("each reason reads in plain words", () => {
  expect(reasonText("minutes_over_stall_rest_limit")).toBe("More minutes than stall rest allows");
  expect(reasonText("something_new")).toBe("Over its limits");
});
