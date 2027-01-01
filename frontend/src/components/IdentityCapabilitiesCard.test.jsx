import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import IdentityCapabilitiesCard from "./IdentityCapabilitiesCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
}));

// The rows as GET /horses/{id}/identity-capabilities answers them (routes/horse_life_facts.capability_table).
const row = (action, extra = {}) => ({ action, route: `POST /horses/{id}/${action}`, who: "barn management",
  available: true, available_to_you: true, reason: null, ...extra });
const TABLE = [
  row("identity_correction", { who: "barn management, while no owner is on file", available_to_you: false }),
  row("passport"),
  row("ownership_recorded_by_management", { available: false, available_to_you: false,
    reason: "Ownership changes only when the new owner accepts a transfer started by the current owner." }),
  row("breeding_records", { route: null, who: "nobody yet", available: false, available_to_you: false,
    reason: "Breeding records have no adopted design yet." }),
];
const answer = (actions) => Promise.resolve({ data: { horse_id: "h-1", actions } });
const refused = (status) => Promise.reject(Object.assign(new Error(String(status)), { response: { status } }));
const standing = (action) => screen.getByTestId(`identity-capability-${action}-standing`);

beforeEach(() => api.get.mockReset());

test("each action says in words who holds it, whether this person may do it, and why it is unavailable", async () => {
  api.get.mockReturnValue(answer(TABLE));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  const list = await screen.findByTestId("identity-capabilities-list");
  expect(api.get).toHaveBeenCalledWith("/horses/h-1/identity-capabilities");
  expect(screen.getByRole("heading", { name: "Identity Actions" })).toBeInTheDocument();

  const correction = screen.getByTestId("identity-capability-identity_correction");
  expect(correction).toHaveTextContent("Correct identity details");
  expect(correction).toHaveTextContent("Who: barn management, while no owner is on file");
  expect(standing("identity_correction")).toHaveTextContent("Someone else does this.");
  expect(standing("passport")).toHaveTextContent("You can do this.");
  expect(standing("ownership_recorded_by_management")).toHaveTextContent(
    "Not available: Ownership changes only when the new owner accepts a transfer started by the current owner.");
  expect(within(screen.getByTestId("identity-capability-breeding_records")).getByText("Who: nobody yet")).toBeInTheDocument();
  expect(standing("breeding_records")).toHaveTextContent("Not available: Breeding records have no adopted design yet.");
  // The route the server also sends is never shown.
  expect(list).not.toHaveTextContent("POST");
  expect(list).not.toHaveTextContent("/horses/");
});

test("identity correction shows the readable horse's personal refusal and preserves standing fallbacks", async () => {
  const readableHorse = "h-1";
  const allowedHorse = "h-2";
  const fallbackHorse = "h-3";
  const correction = row("identity_correction", {
    route: "POST /horses/{id}/corrections",
    who: "barn management, while no owner is on file",
  });
  const refusal = "An owner is on file, so identity changes require owner review.";
  api.get
    .mockResolvedValueOnce({ data: { horse_id: readableHorse, actions: [
      { ...correction, available_to_you: false, denial_reason: refusal },
    ] } })
    .mockResolvedValueOnce({ data: { horse_id: allowedHorse, actions: [correction] } })
    .mockResolvedValueOnce({ data: { horse_id: fallbackHorse, actions: [
      { ...correction, available_to_you: false },
    ] } });

  const { rerender } = render(<IdentityCapabilitiesCard horseId={readableHorse} />);
  expect(await screen.findByText(refusal)).toBe(standing("identity_correction"));
  expect(screen.queryByRole("button")).not.toBeInTheDocument();

  rerender(<IdentityCapabilitiesCard horseId={allowedHorse} />);
  expect(await screen.findByText("You can do this.")).toBe(standing("identity_correction"));

  rerender(<IdentityCapabilitiesCard horseId={fallbackHorse} />);
  expect(await screen.findByText("Someone else does this.")).toBe(standing("identity_correction"));
  expect(screen.queryByText(refusal)).not.toBeInTheDocument();
  expect(api.get.mock.calls).toEqual([
    ["/horses/h-1/identity-capabilities"],
    ["/horses/h-2/identity-capabilities"],
    ["/horses/h-3/identity-capabilities"],
  ]);
  for (const write of [api.post, api.put, api.patch, api.delete]) {
    expect(write).not.toHaveBeenCalled();
  }
});

test("an available action this person does not hold never reads as theirs, whatever else the row carries", async () => {
  api.get.mockReturnValue(answer([row("duplicate_merge", { available_to_you: false })]));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  await screen.findByTestId("identity-capabilities-list");
  expect(standing("duplicate_merge")).toHaveTextContent("Someone else does this.");
  expect(standing("duplicate_merge")).not.toHaveTextContent("You can");
});

test("an unavailable action never reads as yours, even if the row says available_to_you", async () => {
  api.get.mockReturnValue(answer([row("life_events", { available: false, available_to_you: true,
    reason: "Recording birth, retirement, disappearance, return and death is not switched on in this environment." })]));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  await screen.findByTestId("identity-capabilities-list");
  expect(standing("life_events")).toHaveTextContent("Not available: Recording birth");
  expect(standing("life_events")).not.toHaveTextContent("You can");
});

test("an action this screen doesn't know yet still shows, with its reason", async () => {
  api.get.mockReturnValue(answer([row("stud_book", { who: "nobody yet", available: false, available_to_you: false,
    reason: "Stud books have no adopted design yet." })]));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  await screen.findByTestId("identity-capabilities-list");
  expect(screen.getByTestId("identity-capability-stud_book")).toHaveTextContent("Another action");
  expect(standing("stud_book")).toHaveTextContent("Not available: Stud books have no adopted design yet.");
});

test("a failed read says so, never that nothing is available, and Try Again reads again", async () => {
  api.get.mockReturnValueOnce(Promise.reject(new Error("Network Error"))).mockReturnValueOnce(answer(TABLE));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  expect(await screen.findByTestId("identity-capabilities-failed")).toHaveTextContent("Identity actions couldn't be loaded");
  expect(screen.queryByTestId("identity-capabilities-list")).not.toBeInTheDocument();
  expect(screen.queryByTestId("identity-capabilities-empty")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByTestId("identity-capabilities-list")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test.each([
  ["no rows list", { horse_id: "h-1" }],
  ["a row without an action", { actions: [{ available: true }] }],
  ["a row whose availability isn't a yes or no", { actions: [{ action: "passport", available: "yes" }] }],
])("an answer with %s reads as a failed read", async (_name, data) => {
  api.get.mockReturnValue(Promise.resolve({ data }));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  expect(await screen.findByTestId("identity-capabilities-failed")).toBeInTheDocument();
});

test("an answer with no rows says none are listed", async () => {
  api.get.mockReturnValue(answer([]));
  render(<IdentityCapabilitiesCard horseId="h-1" />);
  expect(await screen.findByTestId("identity-capabilities-empty")).toHaveTextContent("No identity actions are listed");
});

test.each([403, 404])("a horse the server won't answer for (%s) shows nothing", async (status) => {
  api.get.mockReturnValue(refused(status));
  const { container } = render(<IdentityCapabilitiesCard horseId="h-1" />);
  await screen.findByTestId("identity-capabilities-loading");
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(container).toBeEmptyDOMElement();
});

test("an answer for a horse the page has left is dropped", async () => {
  let release;
  api.get.mockReturnValueOnce(new Promise((resolve) => { release = resolve; }))
    .mockReturnValueOnce(answer([row("passport", { available_to_you: false })]));
  const { rerender } = render(<IdentityCapabilitiesCard horseId="h-1" />);
  rerender(<IdentityCapabilitiesCard horseId="h-2" />);
  await screen.findByTestId("identity-capabilities-list");
  // h-1's answer arrives inside act, so anything it sets is drawn before the expects below read the page.
  await act(async () => {
    release({ data: { horse_id: "h-1", actions: [row("passport")] } });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(api.get).toHaveBeenLastCalledWith("/horses/h-2/identity-capabilities");
  expect(standing("passport")).toHaveTextContent("Someone else does this.");
});
