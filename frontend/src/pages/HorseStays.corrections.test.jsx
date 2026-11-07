// FF-12-R008: a recorded arrival or departure can be corrected on its screen, with the reason, and the record says so.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StayCorrections } from "./HorseStays";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-1", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => String(v), fmtDateTime: (v) => `at ${v}` }));

const ARRIVED = { actual_at: "2026-11-01T15:00:00Z", local_date: "2026-11-01", location: "Stall 7" };
const stay = (extra = {}) => ({ id: "hst_1", kind: "arrival", version: 4, arrival: ARRIVED, can_correct: true, corrections: [], ...extra });

beforeEach(() => { api.post.mockReset(); window.localStorage.clear(); window.sessionStorage.clear(); });

test("management corrects the place with a reason, and only what changed is sent", async () => {
  const onSaved = jest.fn();
  api.post.mockResolvedValue({ data: stay({ version: 5 }) });
  render(<StayCorrections stay={stay()} userId="mgr-1" onSaved={onSaved} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  expect(screen.getByTestId("horse-stay-correct-location")).toHaveValue("Stall 7");
  expect(screen.getByTestId("horse-stay-correct-save")).toBeDisabled();   // a reason first
  fireEvent.change(screen.getByTestId("horse-stay-correct-location"), { target: { value: "Stall 9" } });
  fireEvent.change(screen.getByTestId("horse-stay-correct-reason"), { target: { value: "Moved before we wrote it down" } });
  fireEvent.click(screen.getByTestId("horse-stay-correct-save"));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horse-stays/hst_1/corrections");
  expect(body).toMatchObject({ version: 4, reason: "Moved before we wrote it down", location: "Stall 9" });
  expect(body).not.toHaveProperty("actual_at");
  expect(body.request_id).toBeTruthy();
});

test("nothing changed is refused before anything is sent", () => {
  render(<StayCorrections stay={stay()} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  fireEvent.change(screen.getByTestId("horse-stay-correct-reason"), { target: { value: "Checking" } });
  fireEvent.click(screen.getByTestId("horse-stay-correct-save"));
  expect(screen.getByRole("alert")).toHaveTextContent("Change the time or the place to correct it.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a stale record keeps the entry and offers the current one", async () => {
  const onReload = jest.fn();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { message: "This record changed since you opened it." } } } });
  render(<StayCorrections stay={stay()} userId="mgr-1" onSaved={jest.fn()} onReload={onReload} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  fireEvent.change(screen.getByTestId("horse-stay-correct-location"), { target: { value: "Stall 9" } });
  fireEvent.change(screen.getByTestId("horse-stay-correct-reason"), { target: { value: "Wrong stall" } });
  fireEvent.click(screen.getByTestId("horse-stay-correct-save"));
  fireEvent.click(await screen.findByTestId("horse-stay-correct-reload"));
  expect(onReload).toHaveBeenCalled();
  expect(screen.getByTestId("horse-stay-correct-reason")).toHaveValue("Wrong stall");
});

test("after a reload, what the person didn't touch follows the new record, so another correction isn't undone", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "This record changed." } } } })
    .mockResolvedValueOnce({ data: stay({ version: 6 }) });
  const { rerender } = render(<StayCorrections stay={stay()} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  fireEvent.change(screen.getByTestId("horse-stay-correct-location"), { target: { value: "Stall 9" } });
  fireEvent.change(screen.getByTestId("horse-stay-correct-reason"), { target: { value: "Wrong stall" } });
  fireEvent.click(screen.getByTestId("horse-stay-correct-save"));
  await screen.findByTestId("horse-stay-correct-reload");
  // Someone else corrected the time meanwhile: version 5.
  rerender(<StayCorrections stay={stay({ version: 5, arrival: { ...ARRIVED, actual_at: "2026-11-01T17:00:00Z" } })} userId="mgr-1"
    onSaved={jest.fn()} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const body = api.post.mock.calls[1][1];
  expect(body).toMatchObject({ version: 5, location: "Stall 9", reason: "Wrong stall" });
  expect(body).not.toHaveProperty("actual_at");
});

test("the record says it was corrected; who and why only where the server sends them", () => {
  const corrections = [{ at: "2026-11-02", by_name: "Mia", reason: "Wrong stall", previous: { actual_at: "2026-11-01T14:00:00Z", location: "Stall 3" } }];
  const { rerender } = render(<StayCorrections stay={stay({ corrections })} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  expect(screen.getByTestId("horse-stay-correction-history")).toHaveTextContent("Corrected 2026-11-02 by Mia: it was recorded as at 2026-11-01T14:00:00Z at Stall 3. Reason: Wrong stall");
  rerender(<StayCorrections stay={stay({ can_correct: false, corrections: [{ at: "2026-11-02", previous: { actual_at: "2026-11-01T14:00:00Z", location: "Stall 3" } }] })}
    userId="tb-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  expect(screen.getByTestId("horse-stay-correction-history")).toHaveTextContent("Corrected 2026-11-02: it was recorded as at 2026-11-01T14:00:00Z at Stall 3.");
  expect(screen.queryByTestId("horse-stay-correct-open")).toBeNull();
});

test("nothing shows before anything is recorded, or for someone who can't correct an uncorrected record", () => {
  const { container, rerender } = render(<StayCorrections stay={stay({ arrival: null, can_correct: false })} userId="g" onSaved={jest.fn()} onReload={jest.fn()} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<StayCorrections stay={stay({ can_correct: false })} userId="g" onSaved={jest.fn()} onReload={jest.fn()} />);
  expect(container).toBeEmptyDOMElement();
});


test("a reload keeps an unsaved correction through a checklist edit, and sets it aside only if the record changed", () => {
  const first = render(<StayCorrections stay={stay()} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  fireEvent.change(screen.getByTestId("horse-stay-correct-reason"), { target: { value: "Wrong stall" } });
  first.unmount();
  // A colleague ticked a checklist item: the case version moved, the record didn't.
  const second = render(<StayCorrections stay={stay({ version: 9 })} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  expect(screen.getByTestId("horse-stay-correct-reason")).toHaveValue("Wrong stall");
  second.unmount();
  // Someone corrected the record itself: the draft is set aside, and the page says so.
  render(<StayCorrections stay={stay({ version: 10, arrival: { ...ARRIVED, location: "Stall 2" } })} userId="mgr-1" onSaved={jest.fn()} onReload={jest.fn()} />);
  expect(screen.getByTestId("horse-stay-correct-set-aside")).toHaveTextContent("changed since your unsaved correction");
  fireEvent.click(screen.getByTestId("horse-stay-correct-open"));
  expect(screen.getByTestId("horse-stay-correct-reason")).toHaveValue("");
});

