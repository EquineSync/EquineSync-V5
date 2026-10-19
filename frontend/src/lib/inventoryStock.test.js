import { hasKnownStockQuantity, parseStockQuantityInput, stockQuantityParts } from "./inventoryStock";
test.each(["0x10", "0b10", "0o10", "1_000", "١٢", "Infinity", "NaN", "1e-"])("%s is not silently interpreted as decimal current stock", value => {
  expect(hasKnownStockQuantity(value)).toBe(false);
  expect(stockQuantityParts(value, "bales")).toEqual({ quantity: "Unknown", unit: "bales" });
  expect(() => parseStockQuantityInput(value)).toThrow(/finite decimal number/);
});
test.each(["0", "-1.5", ".5", "1.", "1e3", "1E-2", " +2.5e+1 "])("%s uses the same decimal/scientific grammar as the API", value => {
  expect(hasKnownStockQuantity(value)).toBe(true);
  expect(parseStockQuantityInput(value)).toBe(Number(value));
  expect(stockQuantityParts(value, "bales").quantity).toBe(String(Number(value)));
});
test.each([undefined, null, "", " "])("blank %s remains unknown during input parsing", value => {
  expect(parseStockQuantityInput(value)).toBeNull();
});
