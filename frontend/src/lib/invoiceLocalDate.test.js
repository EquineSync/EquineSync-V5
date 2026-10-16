import { readFileSync } from "fs";
import { resolve } from "path";
import { spawnSync } from "child_process";

// Each real Node process establishes TZ before Date is initialized. This
// catches UTC/local crossover regressions regardless of the Jest host zone.
const source = readFileSync(resolve(__dirname, "invoiceLocalDate.js"), "utf8");
test.each([
  ["America/Chicago", "2026-10-17T01:00:00Z", "2026-10-16"],
  ["America/Chicago", "2026-01-01T01:00:00Z", "2025-12-31"],
  ["America/Chicago", "2026-03-08T07:59:00Z", "2026-03-08"],
  ["America/Chicago", "2026-03-08T08:01:00Z", "2026-03-08"],
  ["Pacific/Auckland", "2026-10-16T12:00:00Z", "2026-10-17"],
  ["UTC", "2026-10-17T01:00:00Z", "2026-10-17"],
])("invoice creation day in %s at %s is %s", (zone, instant, expected) => {
  const script = `${source}\nprocess.stdout.write(localInvoiceDate(new Date(${JSON.stringify(instant)})));`;
  const result = spawnSync(process.execPath, ["--input-type=module", "-e", script], {
    env: { PATH: process.env.PATH, TZ: zone }, encoding: "utf8",
  });
  expect(result.status).toBe(0);
  expect(result.stderr).toBe("");
  expect(result.stdout).toBe(expected);
});
