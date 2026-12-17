import { eventCents } from "./eventMoney";

test.each(["0,123", "00,123", "0,000", "01,234", "$001,234.56"])(
  "FF-17-R006 a comma-grouped amount with a leading zero %p has no cents value", input => {
    expect(eventCents(input)).toBeNull();
  });

test.each([
  ["0", 0], ["0.00", 0], [".05", 5], ["0.5", 50], ["000.01", 1], ["0123.45", 12345],
  ["1,000", 100000], ["10,000.01", 1000001], ["$99,999.99", 9999999], ["100,000.00", 10000000],
])("FF-17-R006 ordinary or canonically grouped amount %p retains %i cents", (input, cents) => {
  expect(eventCents(input)).toBe(cents);
});

test("FF-17-R006 one cent over the grouped dollar ceiling is refused", () => {
  expect(eventCents("$100,000.01")).toBeNull();
});
