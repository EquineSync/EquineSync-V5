// FF-10-R007 slice 2: review items for rehab steps over their limits; nothing where the lane is off.
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: () => "3 Nov 09:00" }));
jest.mock("./CareWatch", () => ({ restrictionText: () => "" }));
import { api } from "../lib/api";
import { toast } from "sonner";
import RehabReviewItems from "./RehabReviewItems";

const item = { id: "crf_1", task_title: "Walk Comet", reasons: ["minutes_over_task_limit", "surface_differs"],
  recorded_by_name: "Gus", created_at: "2026-11-03T09:00:00Z", check: { total_minutes: 25 } };

beforeEach(() => { jest.clearAllMocks(); });

test("the lane off (the read refused) shows nothing and says so to its parent", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const onAvailable = jest.fn();
  const { container } = render(<RehabReviewItems onAvailable={onAvailable} />);
  await waitFor(() => expect(onAvailable).toHaveBeenCalledWith(false));
  expect(container).toBeEmptyDOMElement();
});

test("a reader who may not review sees nothing, though the lane is on", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const onAvailable = jest.fn();
  const { container } = render(<RehabReviewItems onAvailable={onAvailable} />);
  await waitFor(() => expect(onAvailable).toHaveBeenCalledWith(true));
  expect(container).toBeEmptyDOMElement();
});

test("open items read in plain words and resolve with a note", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item] } }).mockResolvedValue({ data: { items: [] } });
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  render(<RehabReviewItems horseId="h1" />);
  const row = await screen.findByTestId("rehab-review-item-crf_1");
  expect(api.get).toHaveBeenCalledWith("/care/rehab-flags", { params: { horse_id: "h1" } });
  expect(row).toHaveTextContent("More minutes than the session allows · A different surface from the one set");
  expect(row).toHaveTextContent("25 min recorded · Gus");
  expect(screen.getByRole("button", { name: "Review Walk Comet" })).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("rehab-review-open-crf_1"));
  expect(screen.getByRole("textbox", { name: "What was done about it" })).toHaveFocus();
  expect(screen.getByTestId("rehab-review-resolve-crf_1")).toBeDisabled();   // a note first
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/rehab-flags/crf_1/resolve", { note: "Spoke to Gus" }));
  await waitFor(() => expect(screen.queryByTestId("rehab-review-items")).not.toBeInTheDocument());
});

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a 5xx says "could not be loaded" with Try again (a 403 or 404 still
// shows nothing, above); a failed refresh never wipes the rows shown; each read says when it was made on the barn's clock
// (Kiritimati, GMT+14 or "Kiritimati Time": no test machine's).
const BARN_ZONE = "Pacific/Kiritimati";
// The viewer's own zone, as lib/barnTime names it (shortGeneric, else short): what the fallback must show.
const viewerZone = () => { for (const name of ["shortGeneric", "short"]) { try { return new Intl.DateTimeFormat([], { timeZoneName: name }).formatToParts(new Date()).find((part) => part.type === "timeZoneName").value; } catch { /* the next name */ } } return ""; };

test("a failed read says so with Try again and when it was tried, in barn time", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockResolvedValueOnce({ data: { items: [item] } });
  const onAvailable = jest.fn();
  render(<RehabReviewItems timezone={BARN_ZONE} onAvailable={onAvailable} />);
  expect(await screen.findByTestId("rehab-review-items-read-failed"))
    .toHaveTextContent("Rehab sessions over their limits could not be loaded. Check your connection before assuming there are none.");
  expect(onAvailable).toHaveBeenCalledWith(false);   // as before: only a 403 says the lane is on
  expect(screen.getByTestId("rehab-review-items-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("rehab-review-item-crf_1")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-items-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
});

test("a failed refresh after resolving keeps the other rows, with the time they are from and Try again", async () => {
  const second = { ...item, id: "crf_2", task_title: "Trot Comet" };
  api.get.mockResolvedValueOnce({ data: { items: [item, second] } }).mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  render(<RehabReviewItems timezone={BARN_ZONE} />);
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  const stale = await screen.findByTestId("rehab-review-items-stale");
  expect(stale).toHaveTextContent(/Not refreshed since .*(GMT\+14|Kiritimati)/);
  expect(stale).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  // The item the server confirmed as resolved is gone, with its action; the other stays.
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-open-crf_1")).not.toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
});

test("an answer in the wrong shape is a failed read, never a crash", async () => {
  api.get.mockResolvedValueOnce({ data: { items: "x" } });
  render(<RehabReviewItems />);
  expect(await screen.findByTestId("rehab-review-items-read-failed")).toBeInTheDocument();
});

// Review round 1: onAvailable keeps its meaning for the pages that use it (StallRestPanel): on for an answer or a 403;
// off for a 404, a 5xx, a dropped connection, an answer this cannot read, or a failed refresh.
test.each([
  ["a 404", () => api.get.mockRejectedValueOnce({ response: { status: 404 } }), false],
  ["a 403", () => api.get.mockRejectedValueOnce({ response: { status: 403 } }), true],
  ["an answer", () => api.get.mockResolvedValueOnce({ data: { items: [] } }), true],
  ["a dropped connection", () => api.get.mockRejectedValueOnce(new Error("Network Error")), false],
  ["an answer this cannot read", () => api.get.mockResolvedValueOnce({ data: {} }), false],
])("after %s, the lane reads as %p to the parent", async (_what, answer, on) => {
  answer();
  const onAvailable = jest.fn();
  render(<RehabReviewItems onAvailable={onAvailable} />);
  await waitFor(() => expect(onAvailable).toHaveBeenCalled());
  expect(onAvailable).toHaveBeenLastCalledWith(on);
});

test("a failed refresh after an answer reads as off to the parent, as before", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item] } }).mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  const onAvailable = jest.fn();
  render(<RehabReviewItems onAvailable={onAvailable} />);
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await screen.findByTestId("rehab-review-items-stale");
  expect(onAvailable).toHaveBeenLastCalledWith(false);
});

test("without the barn's zone, the time is the viewer's own clock, with its zone named", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item] } });
  render(<RehabReviewItems />);
  await screen.findByTestId("rehab-review-item-crf_1");
  expect(screen.getByTestId("rehab-review-items-checked")).toHaveTextContent(/Checked \d{1,2}[:.]\d{2}(\s?[AaPp]\.?\s?[Mm]\.?)?\s\S+/);
  expect(screen.getByTestId("rehab-review-items-checked")).toHaveTextContent(viewerZone());
});

// CodeRabbit (#1699).
test("a row in the wrong shape is a failed read, never a crash", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [null] } });
  render(<RehabReviewItems />);
  expect(await screen.findByTestId("rehab-review-items-read-failed")).toBeInTheDocument();
});

// CodeRabbit (#1699), second pass: every field the card shows is in its own shape, else the read failed.
test.each([[{ reasons: "x" }], [{ task_title: {} }], [{ check: { total_minutes: "25" } }], [{ recorded_by_name: [] }]])(
  "a row whose shown field is in the wrong shape (%p) is a failed read", async (bad) => {
    api.get.mockResolvedValueOnce({ data: { items: [{ ...item, ...bad }] } });
    render(<RehabReviewItems />);
    expect(await screen.findByTestId("rehab-review-items-read-failed")).toBeInTheDocument();
  });

// The lead (24 Nov 2026, 00:02Z): a 401 means the sign-in has ended. The rows are cleared, with no stale note, and one
// line says to sign in again.
test("a 401 on the first read says to sign in again, never 'could not be loaded', and reads as off to its parent", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  const onAvailable = jest.fn();
  render(<RehabReviewItems timezone={BARN_ZONE} onAvailable={onAvailable} />);
  expect(await screen.findByTestId("rehab-review-items-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("rehab-review-items-read-failed")).not.toBeInTheDocument();
  expect(onAvailable).toHaveBeenCalledWith(false);
});

// The lead (24 Nov 2026), R006-1c: the resolved row is dropped before the refresh answers, so only a row that was never
// resolved shows whether the 401 itself clears the rows. The refresh is held open with that row on the page.
test("a 401 on a refresh after resolving clears the rows shown and says to sign in again, with no stale note", async () => {
  const unresolved = { ...item, id: "crf_2", task_title: "Trot Comet" };
  // The refresh after the resolve, ended by hand.
  let endRefresh;
  api.get.mockResolvedValueOnce({ data: { items: [item, unresolved] } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endRefresh = reject; }));
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  render(<RehabReviewItems timezone={BARN_ZONE} />);
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  // The refresh has not answered, and the row that was never resolved is still shown: only the 401 can clear it.
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-read-signed-out")).not.toBeInTheDocument();

  await act(async () => { endRefresh({ response: { status: 401 } }); });

  expect(screen.getByTestId("rehab-review-items-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-item-crf_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("rehab-review-items-checked")).not.toBeInTheDocument();
});

// The lead (24 Nov 2026, 01:01Z): a row whose decision the server has just confirmed is known to be decided. It is
// dropped at once, whatever the refresh then does; the other rows stay, marked if the refresh fails. A decision
// that fails keeps its row, with its error.
const resolveFirst = async () => {
  await userEvent.click(await screen.findByTestId("rehab-review-open-crf_1"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
};

test("a resolve the server confirms drops its item at once, before the refresh answers", async () => {
  const second = { ...item, id: "crf_2", task_title: "Trot Comet" };
  api.get.mockResolvedValueOnce({ data: { items: [item, second] } }).mockReturnValueOnce(new Promise(() => {}));
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  render(<RehabReviewItems />);
  await resolveFirst();
  await waitFor(() => expect(screen.queryByTestId("rehab-review-item-crf_1")).not.toBeInTheDocument());
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
});

test("a resolve that fails keeps its item, with its error", async () => {
  const second = { ...item, id: "crf_2", task_title: "Trot Comet" };
  // The read after the failed resolve stays out, so an item dropped by mistake could not be put back by it.
  api.get.mockResolvedValueOnce({ data: { items: [item, second] } }).mockReturnValueOnce(new Promise(() => {}));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This item was already resolved." } } });
  render(<RehabReviewItems />);
  await resolveFirst();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This item was already resolved."));
  expect(screen.getByTestId("rehab-review-item-crf_1")).toBeInTheDocument();
  expect(screen.getByTestId("rehab-review-item-crf_2")).toBeInTheDocument();
});

// FF-01-R006 (R006-1c), the lead (24 Nov 2026, 02:31Z): a refusal's hiding stays through a later plain failure. The
// refusal stays as it was, so its 403 still reads as "the lane is on" to the parent.
test("an older read's 403 stays through a newer read's failure: the card stays hidden and the lane still reads as on", async () => {
  const second = { ...item, id: "crf_2", task_title: "Trot Comet" };
  const third = { ...item, id: "crf_3", task_title: "Hand-graze Comet" };
  // The read after the first resolve and the read after the second, each ended by hand.
  let endOlder;
  let endNewer;
  api.get.mockResolvedValueOnce({ data: { items: [item, second, third] } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endOlder = reject; }))
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endNewer = reject; }));
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  const onAvailable = jest.fn();
  const { container } = render(<RehabReviewItems onAvailable={onAvailable} />);
  await resolveFirst();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await userEvent.click(screen.getByTestId("rehab-review-open-crf_2"));
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_2"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_2"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  // Both reads are out, and the item never resolved is still shown.
  expect(screen.getByTestId("rehab-review-item-crf_3")).toBeInTheDocument();

  await act(async () => { endOlder({ response: { status: 403 } }); });
  expect(container).toBeEmptyDOMElement();
  expect(onAvailable).toHaveBeenLastCalledWith(true);

  await act(async () => { endNewer({ response: { status: 500 } }); });
  expect(container).toBeEmptyDOMElement();
  expect(onAvailable).toHaveBeenLastCalledWith(true);
});
