import { eventCents, eventMoney } from "./eventMoney";

test.each([
  ["$12.55", 1255], ["1,234.56", 123456], ["$1,234.56", 123456],
  ["$100,000.00", 10000000], ["99,999.99", 9999999], ["0", 0],
  ["0.29", 29], [".05", 5], ["12.", 1200], [" 1.5 ", 150],
])("FF-17-R006 amount %p parses to exactly %i cents", (input, expected) => {
  expect(eventCents(input)).toBe(expected);
});

test.each([
  "1,23.4", "12,34,5", "1234,56", "1234,567", ",123", "1,,234", "1,234,",
  "$100,000.01", "$1,234.567", "$$12", "1$23", "$ 12", "$", "-1", "1e2", "",
])("FF-17-R006 malformed or out-of-range input %p has no cents value", input => {
  expect(eventCents(input)).toBeNull();
});

test.each([[0, "$0.00"], [1, "$0.01"], [123456, "$1,234.56"], [10000000, "$100,000.00"]])(
  "FF-17-R006 %i cents reads back as %s", (cents, expected) => {
    expect(eventMoney(cents)).toBe(expected);
  });
