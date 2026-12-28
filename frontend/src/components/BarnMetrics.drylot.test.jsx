// FF-37-R003 PR 2 (FACILITY_FEATURES=drylot_kind): the capacity card names a dry lot, on its own line, never raw.
import React from "react";
import { act, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: v => String(v || "").slice(0, 10) }));
import { api } from "../lib/api";
import BarnMetrics from "./BarnMetrics";
import routes from "./__fixtures__/barn_metric_routes.json";

const CAPACITY = "facility.capacity_snapshot";
const clone = value => JSON.parse(JSON.stringify(value));
// The real route's answer with its paddock read as a dry lot: every per-kind series keyed "drylot" instead.
function asDrylot(answer) {
  const out = clone(answer);
  for (const value of Object.values(out)) {
    if (value && typeof value === "object" && !Array.isArray(value) && "paddock" in value) {
      value.drylot = value.paddock;
      delete value.paddock;
    }
  }
  return out;
}

test("a dry lot reads as Dry lots on its own line, with its own figures", async () => {
  const table = { "/analytics/metrics": routes.listed, [`/analytics/metrics/${CAPACITY}`]: asDrylot(routes.capacity) };
  api.get.mockImplementation(url => (table[url] ? Promise.resolve({ data: clone(table[url]) }) : Promise.reject({ response: { status: 404 } })));
  await act(async () => { render(<BarnMetrics />); });
  const box = screen.getByTestId("metric-capacity");
  const lot = within(box).getByText("Dry lots").closest("li");
  expect(within(lot).getByText("Usable capacity").nextSibling.textContent).toBe("Unknown: 1 place has no capacity set");
  expect(within(lot).getByText("Horses in").nextSibling.textContent).toBe("0");
  expect(within(box).getByText("Stalls")).toBeInTheDocument();
  expect(within(box).queryByText("drylot")).toBeNull();
  expect(within(box).queryByText("Paddocks")).toBeNull();
});
