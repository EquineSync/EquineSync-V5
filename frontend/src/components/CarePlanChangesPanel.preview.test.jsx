// B12 review C: the owner's copy is shown only in the editor context it was asked in. A preview that answers after the
// editor locked, or after the actor, horse or editor context changed, is dropped (no copy, no error notice), and a lock
// or a restore drops a copy already shown. The editor double is the history tests' one: its capture predicate stands
// for the current authority.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

const mockRead = jest.fn();
const mockExecute = jest.fn();
let mockOptions;
let mockEpoch;
let mockSubject;
let mockControls;
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockOptions = options;
  mockSubject = options.subjectId;
  return {
    read: mockRead, execute: mockExecute, recovery: { status: "inactive" }, ...mockControls,
    capture: () => {
      const epoch = mockEpoch;
      const subject = options.subjectId;
      return () => epoch === mockEpoch && subject === mockSubject && !mockControls.locked;
    },
  };
} }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: value => value }));
import { toast } from "sonner";
import { api } from "../lib/api";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

const SHOWN = { body: "Care plan updated (feeding): Vet advised", reviewed_version: "v7",
  audience_user_ids: ["own"], audience: [{ id: "own", name: "Olive Owner" }] };
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockRead.mockResolvedValue({ data: { changes: [] } });
  mockEpoch = 0;
  mockSubject = null;
  mockControls = { locked: false, pending: false, busy: false, disabled: false };
});
afterEach(() => expect(mockExecute).not.toHaveBeenCalled());

async function openPreview(answer) {
  api.post.mockReturnValueOnce(answer);
  const view = render(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
  await screen.findByTestId("care-plan-changes-empty");
  fireEvent.change(screen.getByTestId("care-plan-value"), { target: { value: "Senior low-starch" } });
  fireEvent.change(screen.getByTestId("care-plan-reason"), { target: { value: "Vet advised" } });
  fireEvent.click(screen.getByTestId("care-plan-notify"));
  await act(async () => { fireEvent.click(screen.getByTestId("care-plan-owner-preview")); });
  expect(api.post).toHaveBeenCalledTimes(1);
  return view;
}
// How each context ends, as the real editor does it: a lock seals the editor (its controls report locked before the
// lock callback runs); an actor or barn change makes the captured context stale; a horse change is another subject.
const CLOSE = {
  "a lock": view => {
    mockControls = { ...mockControls, locked: true, disabled: true };
    view.rerender(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />);
    act(() => mockOptions.onLock());
  },
  "an actor change": view => { mockEpoch += 1; view.rerender(<CarePlanChangesPanel horseId="synthetic-h1" canEdit />); },
  "a horse change": view => view.rerender(<CarePlanChangesPanel horseId="synthetic-h2" canEdit />),
};

// (A horse change before a late success was already dropped, by the copy's key: that row is a control.)
test.each([
  ["a lock", "success"], ["a lock", "rejection"],
  ["an actor change", "success"], ["an actor change", "rejection"],
  ["a horse change", "success"], ["a horse change", "rejection"],
])("B12 C: after %s, a late preview %s shows nothing", async (context, outcome) => {
  const answer = deferred();
  const view = await openPreview(answer.promise);
  CLOSE[context](view);
  await act(async () => {
    if (outcome === "success") answer.resolve({ data: SHOWN });
    else answer.reject({ response: { status: 403, data: { detail: "Private refusal" } } });
  });
  expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument();
  expect(screen.queryByText(SHOWN.body)).not.toBeInTheDocument();
  expect(toast.error).not.toHaveBeenCalled();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
});

test.each(["a lock", "an actor change"])("B12 C: %s drops the owner's copy already shown", async context => {
  const view = await openPreview(Promise.resolve({ data: SHOWN }));
  expect(await screen.findByTestId("care-plan-owner-copy")).toHaveTextContent(SHOWN.body);
  CLOSE[context](view);
  expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument();
  expect(screen.queryByText("Read by: Olive Owner")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
});

test("B12 C: a restore drops the owner's copy shown before it, even when it restores the same values", async () => {
  await openPreview(Promise.resolve({ data: SHOWN }));
  await screen.findByTestId("care-plan-owner-copy");
  // As the real editor restores a saved draft: the form's fields, then its restore callback.
  const saved = { section: "feeding", field: "grain_feed_type", value: "Senior low-starch", reason: "Vet advised", effective: "" };
  act(() => { mockOptions.setForm(saved); mockOptions.onRestore?.({ form: saved }); });
  expect(screen.getByTestId("care-plan-reason")).toHaveValue("Vet advised");
  fireEvent.click(screen.getByTestId("care-plan-notify"));   // a restore leaves "Tell the owner" off
  expect(screen.queryByTestId("care-plan-owner-copy")).not.toBeInTheDocument();
  expect(screen.getByTestId("care-plan-owner-preview")).toBeInTheDocument();
  expect(screen.getByTestId("care-plan-submit")).toBeDisabled();
});
