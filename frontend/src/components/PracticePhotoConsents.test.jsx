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
    name: `Withdraw photo consent: “Two-point position, 3 x 1 minute” for Tia. Reviewer: Sam Trainer. Granted ${when}` });
  expect(withdraw).toHaveTextContent(/^Withdraw$/);
  expect(withdraw.getAttribute("aria-label")).not.toMatch(/aaaaaaa1/);
  // Nothing the server could name: the date stays, the reference still never labels the button.
  expect(second).toHaveTextContent(/^Granted at a former barn .* Withdraw Reference ending bbbbbbbb$/);
  expect(within(second).getByRole("button", { name: /^Withdraw photo consent: Granted at a former barn / }))
    .not.toHaveAccessibleName(/bbbbbbbb/);
  api.delete.mockResolvedValue({ status: 204 });
  api.get.mockResolvedValue({ data: [bare] });
  fireEvent.click(withdraw);
  expect(await screen.findByText("Photo consent withdrawn.")).toBeVisible();
  expect(api.delete).toHaveBeenCalledWith("/practice-media/" + labelled.consent_id,
    { _expectedUser: "guardian", _expectedBarn: "barn-a" });
  await waitFor(() => expect(screen.getAllByRole("listitem")).toHaveLength(1));
});

test("an item text of 60 characters is shown whole, however many code units it takes", async () => {
  const text = "No stirrups 🐴 sitting trot, two full laps on each rein today";
  expect([...text]).toHaveLength(60);
  expect(text.length).toBe(61);
  api.get.mockResolvedValue({ data: [{ ...labelled, item_text: text }] });
  render(<PracticePhotoConsents />);
  expect(await screen.findByRole("listitem")).toHaveTextContent(`“${text}” for Tia.`);
});

test("no period ever follows the item's closing quote, with or without a rider", async () => {
  const id = n => "c".repeat(63) + n;
  const shown = [
    [{ item_text: "Trot poles." }, "“Trot poles.” Granted"],
    [{ item_text: "Two-point position", reviewer_name: "Sam Trainer" }, "“Two-point position.” Reviewer: Sam Trainer. Granted"],
    [{ item_text: "Trot poles.", rider_name: "Tia", reviewer_name: "Sam Trainer" },
      "“Trot poles.” for Tia. Reviewer: Sam Trainer. Granted"],
    [{ item_text: "Can you sit the trot?" }, "“Can you sit the trot?” Granted"],
    [{ item_text: "Walk to trot transitions on a twenty metre circle, keeping…", reviewer_name: "Sam Trainer" },
      "“Walk to trot transitions on a twenty metre circle, keeping…” Reviewer: Sam Trainer. Granted"],
    [{ item_text: "Whoa!" }, "“Whoa!” Granted"],
    [{ item_text: "Sit tall. Heels down" }, "“Sit tall. Heels down.” Granted"],  // a stop mid-text is not the end
    [{ item_text: "Trot poles. " }, "“Trot poles.” Granted"],
    [{ item_text: "Warm-up:" }, "“Warm-up.” Granted"],
    [{ item_text: "Use the voice aid “whoa.”" }, "“Use the voice aid “whoa.”” Granted"],  // its own quote keeps its stop
  ];
  api.get.mockResolvedValue({ data: shown.map(([labels], n) => ({ consent_id: id(n), granted_at: labelled.granted_at, ...labels })) });
  render(<PracticePhotoConsents />);
  const rows = await screen.findAllByRole("listitem");
  const when = new Date(labelled.granted_at).toLocaleString();
  shown.forEach(([, text], n) => {
    const line = `${text} ${when}`;
    expect(rows[n].textContent.slice(0, line.length)).toBe(line);
    expect(within(rows[n]).getByRole("button", { name: `Withdraw photo consent: ${text} ${when}` })).toBeEnabled();
    expect(rows[n].textContent).not.toMatch(/”\./);
  });
});

test.each([
  ["empty item text", { item_text: " " }, /^Granted /],
  ["an item text over 60 characters", { item_text: "x".repeat(61) }, /^Granted /],
  ["a non-string rider", { rider_name: 7 }, /^“Two-point position, 3 x 1 minute\.” Reviewer: Sam Trainer\. Granted /],
  ["an empty reviewer", { reviewer_name: "" }, /^“Two-point position, 3 x 1 minute” for Tia\. Granted /],
  ["a reviewer name over 200 characters", { reviewer_name: "y".repeat(201) }, /^“Two-point position, 3 x 1 minute” for Tia\. Granted /],
])("%s is dropped; the row keeps its date, Withdraw and reference", async (_label, change, shown) => {
  api.get.mockResolvedValue({ data: [{ ...labelled, ...change }, bare] });
  render(<PracticePhotoConsents />);
  const [row, other] = await screen.findAllByRole("listitem");
  expect(row).toHaveTextContent(shown);
  expect(row).toHaveTextContent(/ Withdraw Reference ending aaaaaaa1$/);
  expect(within(row).getByRole("button", { name: /^Withdraw photo consent: / })).toBeEnabled();
  expect(other).toHaveTextContent(/^Granted at a former barn /);
});

test("a malformed consent id still refuses the whole list", async () => {
  api.get.mockResolvedValue({ data: [{ ...labelled, consent_id: "not-an-id" }, bare] });
  render(<PracticePhotoConsents />);
  await act(async () => {});
  expect(api.get).toHaveBeenCalledWith("/my-practice-photo-consents", { _expectedUser: "guardian", _expectedBarn: "barn-a" });
  expect(screen.queryByRole("region", { name: "Practice photo consents" })).toBeNull();
});
