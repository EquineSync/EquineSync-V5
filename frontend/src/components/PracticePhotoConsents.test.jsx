import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import PracticePhotoConsents from "./PracticePhotoConsents";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => null } }));

const labelled = { consent_id: "a".repeat(63) + "1", granted_at: "2026-12-09T13:05:00Z",
  item_text: "Two-point position, 3 x 1 minute", rider_name: "Tia", reviewer_name: "Sam Trainer" };
const bare = { consent_id: "b".repeat(64), granted_at: "2026-12-08T09:00:00Z", former_barn: true };

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "guardian", role: "parent", barn_id: "barn-a" };
});

test("each consent is named by its item, rider, reviewer and date, with the reference last", async () => {
  api.get.mockResolvedValue({ data: [labelled, bare] });
  render(<PracticePhotoConsents />);
  const [first, second] = await screen.findAllByRole("listitem");
  expect(first).toHaveTextContent("“Two-point position, 3 x 1 minute” for Tia. Reviewer: Sam Trainer. Granted");
  expect(first.lastChild).toHaveTextContent("Reference ending aaaaaaa1");
  const when = new Date(labelled.granted_at).toLocaleString();
  const withdraw = within(first).getByRole("button", {
    name: `Withdraw photo consent: “Two-point position, 3 x 1 minute” for Tia. Reviewer: Sam Trainer. granted ${when}` });
  expect(withdraw).toHaveTextContent(/^Withdraw$/);
  expect(withdraw.getAttribute("aria-label")).not.toMatch(/aaaaaaa1/);
  // Nothing the server could name: the date stays, the reference still never labels the button.
  expect(second).toHaveTextContent(/^Granted at a former barn .* Withdraw Reference ending bbbbbbbb$/);
  expect(within(second).getByRole("button", { name: /^Withdraw photo consent: granted at a former barn / }))
    .not.toHaveAccessibleName(/bbbbbbbb/);
  api.delete.mockResolvedValue({ status: 204 });
  api.get.mockResolvedValue({ data: [bare] });
  fireEvent.click(withdraw);
  expect(await screen.findByText("Photo consent withdrawn.")).toBeVisible();
  expect(api.delete).toHaveBeenCalledWith("/practice-media/" + labelled.consent_id,
    { _expectedUser: "guardian", _expectedBarn: "barn-a" });
  await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
});

test.each([
  ["empty item text", { item_text: " " }],
  ["an item text longer than the server sends", { item_text: "x".repeat(61) }],
  ["a non-string rider", { rider_name: 7 }],
  ["an empty reviewer", { reviewer_name: "" }],
])("a list with %s is refused and nothing is shown", async (_label, change) => {
  api.get.mockResolvedValue({ data: [{ ...labelled, ...change }] });
  render(<PracticePhotoConsents />);
  await act(async () => {});
  expect(api.get).toHaveBeenCalledWith("/my-practice-photo-consents", { _expectedUser: "guardian", _expectedBarn: "barn-a" });
  expect(screen.queryByRole("region", { name: "Practice photo consents" })).toBeNull();
  expect(screen.queryByText(/Two-point|Tia|Trainer/)).toBeNull();
});
