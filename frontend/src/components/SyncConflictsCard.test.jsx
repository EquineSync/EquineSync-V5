// WS-D4: held writes are shown for review; only barn management (admin, barn owner, barn manager) can decide.
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import SyncConflictsCard from "./SyncConflictsCard";
import WidgetBoundary from "./WidgetBoundary";

const held = { id: "sc_1", kind: "medication_log", item_label: "Bute", differences: ["notes"], queued_at: "2026-09-22T07:00:00Z", incoming_written_id: null };

test("a barn manager sees the held note and can keep the existing record", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } }).mockResolvedValueOnce({ data: { items: [], count: 0 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-sc_1")).toHaveTextContent("Medication note");
  expect(screen.getByTestId("sync-conflict-sc_1")).toHaveTextContent("Differs in: notes");
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/sync-conflicts/sc_1/resolve", { decision: "keep_existing" }));
  await waitFor(() => expect(screen.queryByTestId("sync-conflicts-card")).toBeNull());
});

test("a barn owner is barn management and can decide too", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_owner" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-keep-sc_1")).toBeInTheDocument();
});

test("a groom sees the held note but no decision buttons", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard horseId="h1" />);
  expect(await screen.findByTestId("sync-conflict-readonly-sc_1")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-keep-sc_1")).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/sync-conflicts", { params: { status: "open", horse_id: "h1" } });
});

// FF-39-R006 D5: a daily-check change that arrived after a newer edit is held, not applied. It is one record's change,
// so the decisions are to keep the check as it is or to apply the change; "both were real" is not one of them.
const heldChange = { id: "sc_2", kind: "daily_check_amend", item_label: "water", differences: ["notes", "status"],
  queued_at: "2026-12-27T07:00:00Z", incoming_written_id: null, existing_amended_at: "2026-12-27T08:00:00Z" };

test("a held daily-check change is named as one, and a barn manager can apply it", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } }).mockResolvedValueOnce({ data: { items: [], count: 0 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  expect(row).toHaveTextContent("Daily check change · water");
  expect(row).toHaveTextContent("Held, not written. Differs in: notes, status.");
  expect(within(row).getByTestId("sync-conflict-keep-sc_2")).toHaveTextContent("Keep Existing");
  expect(within(row).queryByTestId("sync-conflict-both-sc_2")).toBeNull();
  fireEvent.click(within(row).getByRole("button", { name: "Apply This Change" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/sync-conflicts/sc_2/resolve",
    { decision: "write_incoming", existing_amended_at: "2026-12-27T08:00:00Z" }));
  await waitFor(() => expect(screen.queryByTestId("sync-conflicts-card")).toBeNull());
});

test("a held duplicate still offers Both Were Real, and no Apply This Change", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held, heldChange], count: 2 } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_1");
  expect(within(row).getByTestId("sync-conflict-both-sc_1")).toHaveTextContent("Both Were Real, Save It");
  expect(within(row).queryByRole("button", { name: "Apply This Change" })).toBeNull();
});

test("a list of held changes is not described as duplicates", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflicts-change-intro")).toHaveTextContent(
    "These daily check changes arrived after a newer edit to the same check. They were not applied; choose what to keep.");
  expect(screen.queryByText(/arrived while a matching record already existed/)).toBeNull();
});

test("a list with duplicates and changes describes both", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held, heldChange], count: 2 } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflicts-change-intro")).toBeInTheDocument();
  expect(screen.getByText(/arrived while a matching record already existed/)).toBeInTheDocument();
});

test("a held change the server will not apply keeps its row and shows why", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } });
  const why = "A later change by the same person is already on this check, so this older change cannot be applied. Choose Keep Existing.";
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: why } } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Apply This Change" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(why);
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
});

test("a groom sees a held change but cannot apply it", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-readonly-sc_2")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Apply This Change" })).toBeNull();
});

test("nothing renders when nothing is held", async () => {
  useAuth.mockReturnValue({ user: { role: "admin" } });
  api.get.mockResolvedValueOnce({ data: { items: [], count: 0 } });
  const { container } = render(<SyncConflictsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="sync-conflicts-card"]')).toBeNull();
});

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a failed read never reads as "nothing held", a failed refresh never
// wipes the rows shown, and each read says when it was made on the barn's clock (Kiritimati, GMT+14 or "Kiritimati Time": no test machine's).
const BARN_ZONE = "Pacific/Kiritimati";
// The viewer's own zone, as lib/barnTime names it (shortGeneric, else short): what the fallback must show.
const viewerZone = () => { for (const name of ["shortGeneric", "short"]) { try { return new Intl.DateTimeFormat([], { timeZoneName: name }).formatToParts(new Date()).find((part) => part.type === "timeZoneName").value; } catch { /* the next name */ } } return ""; };

test("a failed first read says so with Try again and when it was tried, in barn time", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  expect(await screen.findByTestId("sync-conflicts-read-failed"))
    .toHaveTextContent("Held writes could not be loaded. Check your connection before assuming there are none.");
  expect(screen.getByTestId("sync-conflicts-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-checked")).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
});

test("without the barn's zone, the time is the viewer's own clock, with its zone named", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } });
  render(<SyncConflictsCard />);
  await screen.findByTestId("sync-conflict-sc_1");
  expect(screen.getByTestId("sync-conflicts-checked")).toHaveTextContent(/Checked \d{1,2}[:.]\d{2}(\s?[AaPp]\.?\s?[Mm]\.?)?\s\S+/);
  expect(screen.getByTestId("sync-conflicts-checked")).toHaveTextContent(viewerZone());
});

test("a failed refresh after a decision keeps the other rows, with the time they are from and Try again", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  api.get.mockResolvedValueOnce({ data: { items: [held, second], count: 2 } }).mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  const stale = await screen.findByTestId("sync-conflicts-stale");
  expect(stale).toHaveTextContent(/Not refreshed since .*(GMT\+14|Kiritimati)/);
  expect(stale).toHaveTextContent(/Checked .*(GMT\+14|Kiritimati)/);
  expect(within(stale).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  // The row the server confirmed as decided is gone, with its actions; the other stays.
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-keep-sc_1")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
});

test("another horse's read starts again: a failure there never shows the last horse's rows", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } }).mockRejectedValueOnce({ response: { status: 500 } });
  const view = render(<SyncConflictsCard horseId="h1" />);
  await screen.findByTestId("sync-conflict-sc_1");
  view.rerender(<SyncConflictsCard horseId="h2" />);
  expect(await screen.findByTestId("sync-conflicts-read-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_1")).toBeNull();
  expect(screen.queryByTestId("sync-conflicts-stale")).toBeNull();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("These field notes arrived");
});

test("an answer in the wrong shape is a failed read, and a refused one still shows nothing", async () => {
  useAuth.mockReturnValue({ user: { role: "admin" } });
  api.get.mockResolvedValueOnce({ data: { items: "x" } });
  const first = render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflicts-read-failed")).toBeInTheDocument();
  first.unmount();
  api.get.mockRejectedValueOnce({ response: { status: 403 } });
  const before = api.get.mock.calls.length;
  const { container } = render(<SyncConflictsCard />);
  await waitFor(() => expect(api.get.mock.calls.length).toBe(before + 1));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(container).toBeEmptyDOMElement();
});

// CodeRabbit (#1699).
test("a row in the wrong shape is a failed read, never a crash", async () => {
  useAuth.mockReturnValue({ user: { role: "admin" } });
  api.get.mockResolvedValueOnce({ data: { items: [null] } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflicts-read-failed")).toBeInTheDocument();
});

test("a refresh after a decision on the last horse never replaces the next horse's rows", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const other = { ...held, id: "sc_2", item_label: "Wormer" };
  let answerNext;
  let decided;
  api.get.mockImplementation((path, config) => (config?.params?.horse_id === "h2"
    ? new Promise((resolve) => { answerNext = resolve; })
    : Promise.resolve({ data: { items: [held], count: 1 } })));
  api.post.mockImplementation(() => new Promise((resolve) => { decided = resolve; }));
  const view = render(<SyncConflictsCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  view.rerender(<SyncConflictsCard horseId="h2" />);
  await act(async () => { decided({ data: { status: "resolved" } }); });   // the decision on h1 lands after the switch
  await act(async () => { answerNext({ data: { items: [other], count: 1 } }); });
  expect(await screen.findByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_1")).toBeNull();
  api.get.mockReset();
  api.post.mockReset();
});

// CodeRabbit (#1699), second pass: every field the card shows is in its own shape, else the read failed.
test.each([[{ differences: "dose" }], [{ item_label: {} }], [{ kind: 3 }], [{ queued_at: {} }]])(
  "a row whose shown field is in the wrong shape (%p) is a failed read", async (bad) => {
    useAuth.mockReturnValue({ user: { role: "admin" } });
    api.get.mockResolvedValueOnce({ data: { items: [{ ...held, ...bad }] } });
    render(<SyncConflictsCard />);
    expect(await screen.findByTestId("sync-conflicts-read-failed")).toBeInTheDocument();
  });

// CodeRabbit (#1699), third pass: a kind the card has no label for is shown as it came, even one named like a property
// every object has.
test("an unknown kind, even one named __proto__, is shown as it came, never a crash", async () => {
  useAuth.mockReturnValue({ user: { role: "admin" } });
  api.get.mockResolvedValueOnce({ data: { items: [{ ...held, kind: "__proto__" }] } });
  render(<SyncConflictsCard />);
  expect(await screen.findByTestId("sync-conflict-sc_1")).toHaveTextContent("__proto__");
});

// The lead (24 Nov 2026, 00:02Z): a 401 means the sign-in has ended. The rows are cleared, with no stale note, and one
// line says to sign in again.
test("a 401 on the first read says to sign in again, never 'could not be loaded'", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  expect(await screen.findByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
  expect(screen.queryByTestId("sync-conflicts-read-failed")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
});

// The lead (24 Nov 2026), R006-1c: the decided row is dropped before the refresh answers, so only a row that was never
// decided shows whether the 401 itself clears the rows. The refresh is held open with that row on the page.
test("a 401 on a refresh clears the rows shown and says to sign in again, with no stale note", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const undecided = { ...held, id: "sc_2", item_label: "Banamine" };
  // The refresh after the decision, ended by hand.
  let endRefresh;
  api.get.mockResolvedValueOnce({ data: { items: [held, undecided], count: 2 } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endRefresh = reject; }));
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  // The refresh has not answered, and the row that was never decided is still shown: only the 401 can clear it.
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();

  await act(async () => { endRefresh({ response: { status: 401 } }); });

  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_2")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-checked")).not.toBeInTheDocument();
});

test("a 401 does not trip the card's boundary: nothing is thrown or reported", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  render(
    <WidgetBoundary name="SyncConflictsCard" what="Held writes" testid="sync-conflicts-boundary"><SyncConflictsCard /></WidgetBoundary>);
  expect(await screen.findByTestId("sync-conflicts-read-signed-out")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-boundary-read-failed")).not.toBeInTheDocument();
  expect(logged.mock.calls.filter(([first]) => first === "SyncConflictsCard could not be shown")).toHaveLength(0);
  logged.mockRestore();
});

// A count is shown only when there are rows to count: a failed or signed-out read never reads as 0.
test("a failed first read shows no count, never 0", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  await screen.findByTestId("sync-conflicts-read-failed");
  expect(screen.queryByTestId("sync-conflicts-count")).not.toBeInTheDocument();
});

test("a 401 shows no count either", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockRejectedValueOnce({ response: { status: 401 } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  await screen.findByTestId("sync-conflicts-read-signed-out");
  expect(screen.queryByTestId("sync-conflicts-count")).not.toBeInTheDocument();
});

// The independent check of the 401 change: nothing from before the 401 stays beside the sign-in line.
test("a 401 leaves no error line from an earlier decision", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } }).mockRejectedValueOnce({ response: { status: 401 } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "Already decided elsewhere." } } });
  const view = render(<SyncConflictsCard horseId="h1" />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  expect(await screen.findByText("Already decided elsewhere.")).toBeInTheDocument();
  view.rerender(<SyncConflictsCard horseId="h2" />);
  expect(await screen.findByTestId("sync-conflicts-read-signed-out")).toBeInTheDocument();
  expect(screen.queryByText("Already decided elsewhere.")).not.toBeInTheDocument();
});

// The lead (24 Nov 2026, 01:01Z): a row whose decision the server has just confirmed is known to be decided. It is
// dropped at once, whatever the refresh then does; the other rows stay, marked if the refresh fails. A decision
// that fails keeps its row, with its error.
test("a decision the server confirms drops its row at once, before the refresh answers", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  api.get.mockResolvedValueOnce({ data: { items: [held, second], count: 2 } }).mockReturnValueOnce(new Promise(() => {}));
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument());
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
});

test("a decision that fails keeps its row, with its error", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  api.get.mockResolvedValueOnce({ data: { items: [held, second], count: 2 } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "Already decided elsewhere." } } });
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  expect(await screen.findByText("Already decided elsewhere.")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-keep-sc_1")).toBeInTheDocument();
  expect(screen.getByTestId("sync-conflict-sc_2")).toBeInTheDocument();
});

// The reviewer's check of 65a812e0 (wrong data, under the lead's freeze): with the last row decided and the refresh
// failed, there is nothing to count or to choose, only when it was last refreshed.
test("the last row decided, then a failed refresh: no count and nothing to choose, only the stale note", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [held], count: 1 } }).mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard timezone={BARN_ZONE} />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  expect(await screen.findByTestId("sync-conflicts-stale")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-count")).not.toBeInTheDocument();
  expect(screen.getByTestId("sync-conflicts-card")).not.toHaveTextContent("These field notes arrived");
});

// CodeRabbit's summary at f9bb6b92 (security, low; under the lead's freeze): a card's older read that is refused or
// finds the sign-in ended is never lost behind a newer read that merely failed.
test.each([[401, "sync-conflicts-read-signed-out"], [403, null]])(
  "an older read that answers %s after a newer read failed still removes the rows", async (status, line) => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  const third = { ...held, id: "sc_3", item_label: "Wormer" };
  let endOlder;
  api.get.mockResolvedValueOnce({ data: { items: [held, second, third], count: 3 } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endOlder = reject; }))   // the read after the first decision
    .mockRejectedValueOnce({ response: { status: 500 } });                             // the read after the second
  api.post.mockResolvedValue({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  expect(await screen.findByTestId("sync-conflicts-stale")).toBeInTheDocument();   // the newer read failed
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  await act(async () => { endOlder({ response: { status } }); });
  expect(screen.queryByTestId("sync-conflict-sc_3")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  if (line) expect(screen.getByTestId(line)).toBeInTheDocument();
  else expect(screen.queryByTestId("sync-conflicts-card")).not.toBeInTheDocument();
  api.get.mockReset();
  api.post.mockReset();
});

// The other half of the same rule: a newer answer shows the reader may see the rows, so an older read's refusal
// that lands after it changes nothing.
test("an older read that is refused after a newer read answered changes nothing", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  const third = { ...held, id: "sc_3", item_label: "Wormer" };
  let endOlder;
  api.get.mockResolvedValueOnce({ data: { items: [held, second, third], count: 3 } })
    .mockReturnValueOnce(new Promise((_resolve, reject) => { endOlder = reject; }))   // the read after the first decision
    .mockResolvedValueOnce({ data: { items: [third], count: 1 } });                    // the read after the second answers
  api.post.mockResolvedValue({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await act(async () => { await Promise.resolve(); });   // the newer answer is applied
  await act(async () => { endOlder({ response: { status: 403 } }); });
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  expect(screen.queryByTestId("sync-conflicts-stale")).not.toBeInTheDocument();
  api.get.mockReset();
  api.post.mockReset();
});

// FF-01-R006 (R006-1c), the lead (24 Nov 2026, 02:31Z): the cards' shared read keeps the sign-in line, and a refusal's
// hiding, through a later plain failure: a 5xx, no response, or an answer the card cannot read. A newer answer still
// replaces either, and a newer refusal still replaces the sign-in line.
// Two decisions leave two reads out; the third row is never decided, so it shows what each read's end does.
const twoReadsOut = async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const second = { ...held, id: "sc_2", item_label: "Banamine" };
  const third = { ...held, id: "sc_3", item_label: "Wormer" };
  // `older` is the read after the first decision, `newer` the read after the second; the test ends each by hand.
  const older = {};
  const newer = {};
  api.get.mockResolvedValueOnce({ data: { items: [held, second, third], count: 3 } })
    .mockReturnValueOnce(new Promise((resolve, reject) => { older.answer = resolve; older.fail = reject; }))
    .mockReturnValueOnce(new Promise((resolve, reject) => { newer.answer = resolve; newer.fail = reject; }));
  api.post.mockResolvedValue({ data: { status: "resolved" } });
  const view = render(<SyncConflictsCard />);
  fireEvent.click(await screen.findByTestId("sync-conflict-keep-sc_1"));
  await waitFor(() => expect(screen.queryByTestId("sync-conflict-sc_1")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("sync-conflict-keep-sc_2"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  // Both reads are out, and the row never decided is still shown.
  expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
  return { older, newer, view, third };
};
const PLAIN_FAILURES = [
  ["fails with a 500", (read) => read.fail({ response: { status: 500 } })],
  ["gets no response", (read) => read.fail(new Error("Network Error"))],
  ["answers in a shape the card cannot read", (read) => read.answer({ data: { items: "x" } })],
];

test.each(PLAIN_FAILURES)(
  "after an older read's 401, a newer read that %s leaves the sign-in line, never 'could not be loaded'", async (_what, end) => {
    const { older, newer } = await twoReadsOut();
    await act(async () => { older.fail({ response: { status: 401 } }); });
    expect(screen.getByTestId("sync-conflicts-read-signed-out")).toBeInTheDocument();
    expect(screen.queryByTestId("sync-conflict-sc_3")).not.toBeInTheDocument();

    await act(async () => { end(newer); });

    expect(screen.getByTestId("sync-conflicts-read-signed-out")).toHaveTextContent("Sign in again to see this.");
    expect(screen.queryByTestId("sync-conflicts-read-failed")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("sync-conflicts-checked")).not.toBeInTheDocument();
    expect(screen.queryByTestId("sync-conflict-sc_3")).not.toBeInTheDocument();
  });

test.each([403, 404].flatMap((status) => PLAIN_FAILURES.map(([what, end]) => [status, what, end])))(
  "after an older read's %s, a newer read that %s leaves the card hidden", async (status, _what, end) => {
    const { older, newer, view } = await twoReadsOut();
    await act(async () => { older.fail({ response: { status } }); });
    expect(view.container).toBeEmptyDOMElement();

    await act(async () => { end(newer); });

    expect(view.container).toBeEmptyDOMElement();
  });

test.each([[401, "the sign-in line"], [403, "the hiding"]])(
  "after an older read's %s, a newer read that answers still shows its rows, in place of %s", async (status) => {
    const { older, newer, third } = await twoReadsOut();
    await act(async () => { older.fail({ response: { status } }); });
    expect(screen.queryByTestId("sync-conflict-sc_3")).not.toBeInTheDocument();

    await act(async () => { newer.answer({ data: { items: [third], count: 1 } }); });

    expect(screen.getByTestId("sync-conflict-sc_3")).toBeInTheDocument();
    expect(screen.getByTestId("sync-conflicts-checked")).toBeInTheDocument();
    expect(screen.queryByTestId("sync-conflicts-read-signed-out")).not.toBeInTheDocument();
  });

test.each([403, 404])("after an older read's 401, a newer read that is refused (%s) still hides the card", async (status) => {
  const { older, newer, view } = await twoReadsOut();
  await act(async () => { older.fail({ response: { status: 401 } }); });
  expect(screen.getByTestId("sync-conflicts-read-signed-out")).toBeInTheDocument();

  await act(async () => { newer.fail({ response: { status } }); });

  expect(view.container).toBeEmptyDOMElement();
});

// FF-39-R006 D4: the list names the fields that differ; a held write's values are read one at a time, beside its record's,
// and a decision on a held change names the check version the screen showed.
const comparison = {
  id: "sc_2", kind: "daily_check_amend", item_label: "water", held_at: "2026-12-27T07:00:00Z", held_by_name: "Pat Groom",
  record_at: "2026-12-27T08:00:00Z", existing_amended_at: "2026-12-27T08:00:00Z", edited_since_hold: false,
  fields: [
    { field: "notes", current: "topped up", proposed: "bucket cracked", differs: true },
    { field: "payload", current: {}, proposed: { water: { bucket_ok: false } }, differs: true },
    { field: "status", current: "ok", proposed: null, differs: true },
  ],
};

test("Compare Values shows the check beside the held change, with when and by whom it was made", async () => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } }).mockResolvedValueOnce({ data: comparison });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  expect(row).not.toHaveTextContent("bucket cracked");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  const values = await within(row).findByTestId("sync-conflict-values-sc_2");
  expect(api.get).toHaveBeenLastCalledWith("/sync-conflicts/sc_2/comparison");
  expect(within(values).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Field", "On Record", "Held Change"]);
  expect(within(values).getByTestId("sync-conflict-value-sc_2-notes")).toHaveTextContent("notestopped upbucket cracked");
  expect(within(values).getByTestId("sync-conflict-value-sc_2-payload")).toHaveTextContent("payloadNot setwater: bucket_ok: No");
  expect(within(values).getByTestId("sync-conflict-value-sc_2-status")).toHaveTextContent("statusokNot set");
  expect(values).toHaveTextContent(
    "Held change made 2026-12-27T07:00:00Z by Pat Groom. On record since 2026-12-27T08:00:00Z.");
  expect(within(row).getByTestId("sync-conflict-readonly-sc_2")).toBeInTheDocument();   // a groom still decides nothing
  fireEvent.click(within(row).getByRole("button", { name: "Hide Values" }));
  expect(within(row).queryByTestId("sync-conflict-values-sc_2")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);   // closing reads nothing
});

test.each([
  ["no name", { held_by_name: null }, "Held change made 2026-12-27T07:00:00Z. On record since 2026-12-27T08:00:00Z."],
  ["no time", { held_at: null }, "On record since 2026-12-27T08:00:00Z."],
])("the comparison's source line with %s says only what it knows", async (_, missing, line) => {
  useAuth.mockReturnValue({ user: { role: "groom" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } })
    .mockResolvedValueOnce({ data: { ...comparison, ...missing } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  const values = await within(row).findByTestId("sync-conflict-values-sc_2");
  expect(within(values).getByText(/On record since/).textContent.trim()).toBe(line);
  expect(values).not.toHaveTextContent("Pat Groom");
  if ("held_at" in missing) expect(values).not.toHaveTextContent("Held change made");   // no time: no held sentence at all
});

test("a decision on a held change names the version its comparison showed", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } })
    .mockResolvedValueOnce({ data: { ...comparison, existing_amended_at: "2026-12-27T09:00:00Z" } })
    .mockResolvedValueOnce({ data: { items: [], count: 0 } });
  api.post.mockResolvedValueOnce({ data: { status: "resolved" } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  await within(row).findByTestId("sync-conflict-values-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Apply This Change" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/sync-conflicts/sc_2/resolve",
    { decision: "write_incoming", existing_amended_at: "2026-12-27T09:00:00Z" }));
});

test("a change another review moved on closes its values and reads the list again", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  const moved = { ...heldChange, existing_amended_at: "2026-12-27T09:30:00Z", differences: ["status"] };
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } }).mockResolvedValueOnce({ data: comparison })
    .mockResolvedValueOnce({ data: { items: [moved], count: 1 } });
  const why = "This check changed after you opened this list. Look at this change again before you choose.";
  api.post.mockRejectedValueOnce({ response: { status: 409,
    data: { detail: { code: "sync_conflict_version_changed", message: why } } } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  await within(row).findByTestId("sync-conflict-values-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Keep Existing" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(why);
  await waitFor(() => expect(screen.getByTestId("sync-conflict-sc_2")).toHaveTextContent("Differs in: status."));
  expect(api.get).toHaveBeenCalledTimes(3);
  expect(screen.queryByTestId("sync-conflict-values-sc_2")).toBeNull();
});

test("a comparison of a check edited since the hold says so and offers Keep Existing only", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } })
    .mockResolvedValueOnce({ data: { ...comparison, edited_since_hold: true } });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  expect(await within(row).findByTestId("sync-conflict-edited-sc_2")).toHaveTextContent(
    "This check was edited after this change was held, so it cannot be applied. Choose Keep Existing.");
  expect(within(row).queryByRole("button", { name: "Apply This Change" })).toBeNull();
  expect(within(row).getByRole("button", { name: "Keep Existing" })).toBeInTheDocument();
});

test("a comparison that could not be read says so, and Compare Values tries again", async () => {
  useAuth.mockReturnValue({ user: { role: "barn_manager" } });
  api.get.mockResolvedValueOnce({ data: { items: [heldChange], count: 1 } })
    .mockRejectedValueOnce({ response: { status: 500 } }).mockResolvedValueOnce({ data: comparison });
  render(<SyncConflictsCard />);
  const row = await screen.findByTestId("sync-conflict-sc_2");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  expect(await within(row).findByTestId("sync-conflict-values-failed-sc_2")).toHaveTextContent(
    "These values could not be loaded. Choose Compare Values to try again.");
  fireEvent.click(within(row).getByRole("button", { name: "Compare Values" }));
  expect(await within(row).findByTestId("sync-conflict-values-sc_2")).toBeInTheDocument();
  expect(within(row).queryByTestId("sync-conflict-values-failed-sc_2")).toBeNull();
});
