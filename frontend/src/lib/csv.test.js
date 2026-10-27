// FF-37-R010: exported CSV cells never open as spreadsheet formulas.
import { csvCell } from "./csv";

test.each([
  ["=HYPERLINK(\"http://x\")", "\"'=HYPERLINK(\"\"http://x\"\")\""],
  ["+1+1", "\"'+1+1\""], ["-2+3", "\"'-2+3\""], ["@SUM(A1)", "\"'@SUM(A1)\""],
  ["\tcmd", "\"'\tcmd\""], ["\rcmd", "\"'\rcmd\""],
])("a formula-like value %p is written as text", (value, expected) => {
  expect(csvCell(value)).toBe(expected);
});

test("ordinary text, quotes, empty values and numbers are unchanged", () => {
  expect(csvCell("Stall 4")).toBe('"Stall 4"');
  expect(csvCell('He said "hi"')).toBe('"He said ""hi"""');
  expect(csvCell(null)).toBe('""');
  expect(csvCell(undefined)).toBe('""');
  expect(csvCell(-12.5)).toBe('"-12.5"');
  expect(csvCell(0)).toBe('"0"');
  expect(csvCell('{"status":"hold"}')).toBe('"{""status"":""hold""}"');
});

test("a signed decimal string, such as an amount, stays a number", () => {
  expect(csvCell("-50.00")).toBe('"-50.00"');
  expect(csvCell("+15.00")).toBe('"+15.00"');
  expect(csvCell("-7")).toBe('"-7"');
  // ...but an expression that merely starts like one is still text.
  expect(csvCell("-50.00+1")).toBe("\"'-50.00+1\"");
  expect(csvCell("-1e3")).toBe("\"'-1e3\"");
});
