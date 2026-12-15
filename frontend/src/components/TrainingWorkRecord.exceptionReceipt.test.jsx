import React from "react";
import { render, screen } from "@testing-library/react";
import { api } from "../lib/api";
import TrainingWorkRecord from "./TrainingWorkRecord";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

const fees = "Fees unchanged by this exception.";
const commitment = "Weekly commitment unchanged by this exception.";

async function openReceipt(flags) {
  const date = "2026-11-23";
  const trainer = { id: "trainer1", role: "trainer" };
  const scope = { capture: () => () => true, requestConfig: { _expectedUser: trainer.id, _expectedBarn: "barn1" } };
  const row = {
    id: "work1", horse_id: "horse1", trainer_user_id: trainer.id, date, version: 2, state: "exception",
    slot: 1, planned_category: "ride", corrections: [],
    exception: {
      kind: "weather", reason: "Arena flooded", makeup: "per_policy", actual_segments: [],
      policy: { terms_version: 1, text: "Review makeup with the trainer." }, ...flags,
    },
  };
  api.get.mockResolvedValueOnce({
    data: { date, open: [], outside_enrollment: [], settled_for_this_day: [row], truncated: false },
  });
  render(<TrainingWorkRecord selection={{ id: row.id, date }} horseId={row.horse_id} user={trainer}
    scope={scope} zone="America/Chicago" />);
  await screen.findByText("Arena flooded");
  expect(api.get).toHaveBeenCalledWith("/training-work/queue", { ...scope.requestConfig, params: { date } });
}

beforeEach(() => api.get.mockReset());

test("R008 shows both unchanged outcomes on the recorded exception when the receipt confirms both", async () => {
  await openReceipt({ fees_changed: false, commitment_changed: false });
  expect(screen.queryByText(fees)).not.toBeNull();
  expect(screen.queryByText(commitment)).not.toBeNull();
});

test("R008 unchanged fees do not imply an unchanged weekly commitment", async () => {
  await openReceipt({ fees_changed: false, commitment_changed: true });
  expect(screen.queryByText(fees)).not.toBeNull();
  expect(screen.queryByText(commitment)).toBeNull();
});

test("R008 an unchanged weekly commitment does not imply unchanged fees", async () => {
  await openReceipt({ fees_changed: true, commitment_changed: false });
  expect(screen.queryByText(commitment)).not.toBeNull();
  expect(screen.queryByText(fees)).toBeNull();
});

test.each([
  ["absent", {}],
  ["null", { fees_changed: null, commitment_changed: null }],
  ["non-boolean", { fees_changed: 0, commitment_changed: "false" }],
])("R008 makes no unchanged claim when the receipt flags are %s", async (_kind, flags) => {
  await openReceipt(flags);
  expect(screen.queryByText(fees)).toBeNull();
  expect(screen.queryByText(commitment)).toBeNull();
});
