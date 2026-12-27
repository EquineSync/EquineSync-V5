import { ARRANGEABLE_DASHBOARDS, moveKey, orderCards } from "./cardOrder";

// FF-01-R006 clause 4: a saved order only rearranges the cards a dashboard renders. It never adds, drops or repeats one.

const cards = ["a", "b", "c", "d"].map((key) => ({ key, title: key.toUpperCase() }));
const keys = (list) => list.map((card) => card.key);

test("the saved order comes first, and cards it doesn't name follow in their starting place", () => {
  expect(keys(orderCards(cards, ["c", "a"]))).toEqual(["c", "a", "b", "d"]);
  expect(keys(orderCards(cards, ["d", "c", "b", "a"]))).toEqual(["d", "c", "b", "a"]);
});

test("no saved order, an empty one or a malformed one shows the starting order", () => {
  for (const saved of [undefined, null, [], "c", { c: 1 }, 7]) expect(keys(orderCards(cards, saved))).toEqual(["a", "b", "c", "d"]);
});

test.each([
  [["admin_tools", "billing", "c"]],
  [["c", "c", "a", "a"]],
  [["z", "y", "x"]],
  [["my_horse", "daily_care", "rider_overview", "d"]],
])("a saved order naming %j shows exactly the dashboard's own cards, each once", (saved) => {
  const shown = orderCards(cards, saved);
  expect(shown).toHaveLength(cards.length);
  expect([...keys(shown)].sort()).toEqual(["a", "b", "c", "d"]);
  for (const card of shown) expect(cards).toContain(card);   // the very card objects the dashboard built
});

test("a card moves one place, and not past either end", () => {
  expect(moveKey(["a", "b", "c"], "b", -1)).toEqual(["b", "a", "c"]);
  expect(moveKey(["a", "b", "c"], "b", 1)).toEqual(["a", "c", "b"]);
  expect(moveKey(["a", "b", "c"], "a", -1)).toBeNull();
  expect(moveKey(["a", "b", "c"], "c", 1)).toBeNull();
  expect(moveKey(["a", "b", "c"], "q", 1)).toBeNull();
});

test("the arrangeable dashboards are the three personal homes", () => {
  expect(ARRANGEABLE_DASHBOARDS).toEqual(["owner", "guardian", "rider"]);
});
