import { withMergedHorses } from "./ownerNeeded";

test("FF-06-R005: a screen naming work on a merged profile asks for it, keeping its own request settings", () => {
  const signal = {};
  expect(withMergedHorses({ signal, params: { account_id: "a" } })).toEqual({ signal, params: { account_id: "a", include_merged: true } });
  expect(withMergedHorses(undefined)).toEqual({ params: { include_merged: true } });
});
