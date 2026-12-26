// FF-46-R008-F1: the owner's Provider visits panel, against what the real route returns
// (pages/__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import OwnerProviderVisitsPanel from "./OwnerProviderVisitsPanel";
import { ClinicalAskProvider } from "./ClinicalCorrectionRequests";
import routes from "../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const HORSE = "pvs-h1";
const URL_READ = `/horses/${HORSE}/provider-visits`;
const items = routes.owner_visits.items;
const shareable = items.find((row) => row.word_share.can_share);
const planned = items.find((row) => row.state === "planned");
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const serve = (body = routes.owner_visits) => api.get.mockResolvedValue({ data: body });
const withChoice = (word_share) => ({ items: [{ ...shareable, word_share: { ...shareable.word_share, ...word_share } }] });
const show = (entry = "/owner/horses/pvs-h1") => render(<MemoryRouter initialEntries={[entry]}><OwnerProviderVisitsPanel horseId={HORSE} /></MemoryRouter>);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const SHARE = `${URL_READ}/${shareable.id}/share-words`;

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); mockCurrent = true; window.HTMLElement.prototype.scrollIntoView = jest.fn(); });
afterEach(() => { delete window.HTMLElement.prototype.scrollIntoView; });

test("stays away while the switch is off, on a refusal, on a blip, or with no visits", async () => {
  for (const failure of [refused(404), refused(403), new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
  serve({ items: [] });
  const { container } = show();
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("shows each visit, its state and the words the owner is choosing about", async () => {
  serve();
  show();
  const row = await screen.findByTestId(`owner-visit-${shareable.id}`);
  expect(row).toHaveTextContent(shareable.service);
  expect(row).toHaveTextContent(shareable.provider_name);
  expect(shareable.result.notes || shareable.result.service_performed).toBeTruthy();
  expect(row).toHaveTextContent(shareable.result.notes || shareable.result.service_performed);
  expect(within(screen.getByTestId(`owner-visit-${planned.id}`)).getByText("Planned")).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-visit-share-${planned.id}`)).toBeNull();
});

test("says what sharing does before it does anything", async () => {
  serve();
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  expect(api.post).not.toHaveBeenCalled();
  const ask = screen.getByTestId(`owner-visit-confirm-${shareable.id}`);
  expect(ask).toHaveTextContent("The barn's Care Ledger for this horse will show");
  expect(ask).toHaveTextContent("you can stop sharing at any time");
  fireEvent.click(screen.getByText("Not now"));
  expect(screen.queryByTestId(`owner-visit-confirm-${shareable.id}`)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("sharing sends the version on screen, once, then shows what is true now", async () => {
  serve();
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  const yes = screen.getByTestId(`owner-visit-share-yes-${shareable.id}`);
  fireEvent.click(yes);
  fireEvent.click(yes);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(SHARE, { result_version: shareable.result.version, operation_id: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/) }, mockConfig);
  serve(withChoice({ shared: true, can_share: false, can_withdraw: true }));
  await act(async () => { finish({ data: routes.share }); await settle(); });
  expect(toast.success).toHaveBeenCalledWith("Shared with the barn.");
  expect(screen.getByTestId(`owner-visit-shared-${shareable.id}`)).toHaveTextContent("Shared with the barn.");
  expect(screen.getByTestId(`owner-visit-stop-${shareable.id}`)).toBeInTheDocument();
});

test("sharing, stopping and sharing again is a new approval each time", async () => {
  serve();
  api.post.mockResolvedValue({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  serve(withChoice({ ...shareable.word_share, shared: true, can_share: false, can_withdraw: true }));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  fireEvent.click(await screen.findByTestId(`owner-visit-stop-${shareable.id}`).then((stop) => { serve(); return stop; }));
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("a share the barn's ledger holds reads as shared, from what the real route returns", async () => {
  const row = routes.owner_visits_shared.items.find((item) => item.word_share.shared);
  serve(routes.owner_visits_shared);
  show();
  expect(await screen.findByTestId(`owner-visit-shared-${row.id}`)).toHaveTextContent("Shared with the barn.");
  expect(screen.getByTestId(`owner-visit-stop-${row.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-visit-share-${row.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-visit-on-hold-${row.id}`)).toBeNull();
});

test("an answered refusal ends that id, so a new approval can go through", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This share was withdrawn. Share again.")).mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-notice");
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("stopping ends a lost approval's id too", async () => {
  const both = withChoice({ ...shareable.word_share, can_withdraw: true });
  serve(both);
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: routes.share }).mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-notice");
  fireEvent.click(screen.getByText("Not now"));
  fireEvent.click(screen.getByTestId(`owner-visit-stop-${shareable.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Sharing stopped."));
  await waitFor(() => expect(screen.getByTestId(`owner-visit-share-${shareable.id}`)).not.toBeDisabled());
  fireEvent.click(screen.getByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("the bell's link reads again from the same page, so a correction shows at once", async () => {
  const Bell = () => { const go = useNavigate(); return <button type="button" onClick={() => go("/owner/horses/pvs-h1#provider-visits")}>Bell</button>; };
  const row = routes.owner_visits_shared.items.find((item) => item.word_share.shared);
  serve(routes.owner_visits_shared);
  render(<MemoryRouter initialEntries={["/owner/horses/pvs-h1#provider-visits"]}><Bell /><OwnerProviderVisitsPanel horseId={HORSE} /></MemoryRouter>);
  await screen.findByTestId(`owner-visit-shared-${row.id}`);
  serve(routes.owner_visits);
  fireEvent.click(screen.getByText("Bell"));
  await waitFor(() => expect(screen.queryByTestId(`owner-visit-shared-${row.id}`)).toBeNull());
  // The visits twice, and once (FF-46-R008) whether the first visit's Service & Payment can be read: the same visits
  // again ask nothing more about it.
  expect(api.get).toHaveBeenCalledTimes(3);
});

test("a read that fails after an action says the page may be out of date", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  expect(await screen.findByTestId("owner-visits-stale")).toHaveTextContent("out of date");
  fireEvent.click(screen.getByText("Try again"));
  await waitFor(() => expect(screen.queryByTestId("owner-visits-stale")).toBeNull());
});

test("an approval the ledger didn't take isn't called shared", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: { ...routes.share, ledger: "provider_visit_entry_busy" } });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Approved, but it isn't on the barn's Care Ledger yet."));
  expect(toast.success).not.toHaveBeenCalledWith("Shared with the barn.");
});

test("the barn still seeing an earlier version says so, and Stop stays", async () => {
  serve(withChoice({ shared: false, earlier_shown: true, can_share: false, can_withdraw: true, on_hold: false }));
  show();
  expect(await screen.findByTestId(`owner-visit-earlier-${shareable.id}`)).toHaveTextContent("The barn's Care Ledger still shows the earlier version of these notes.");
  expect(screen.getByTestId(`owner-visit-stop-${shareable.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-visit-shared-${shareable.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-visit-on-hold-${shareable.id}`)).toBeNull();
});

test("an approval the barn isn't seeing says so beside its Stop", async () => {
  serve(withChoice({ shared: false, can_share: false, can_withdraw: true, on_hold: true }));
  show();
  expect(await screen.findByTestId(`owner-visit-on-hold-${shareable.id}`)).toHaveTextContent("Sharing was approved on this visit, but it isn't on the barn's Care Ledger right now.");
  expect(screen.getByTestId(`owner-visit-stop-${shareable.id}`)).toBeInTheDocument();
});

test("a question closed by the offer ending stays closed when the offer comes back", async () => {
  const other = { ...shareable, id: "pvs-other", word_share: { ...shareable.word_share, shared: true, can_share: false, can_withdraw: true } };
  const both = (word_share) => ({ items: [{ ...shareable, word_share }, other] });
  serve(both(shareable.word_share));
  api.post.mockRejectedValueOnce(refused(409, "This share was withdrawn. Share again."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  serve(both({ ...shareable.word_share, can_share: false }));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(screen.queryByTestId(`owner-visit-confirm-${shareable.id}`)).toBeNull());
  serve(both(shareable.word_share));   // another visit's Stop reloads the panel with the offer back
  api.post.mockResolvedValueOnce({ data: routes.share });
  fireEvent.click(screen.getByTestId("owner-visit-stop-pvs-other"));
  expect(await screen.findByTestId(`owner-visit-share-${shareable.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-visit-confirm-${shareable.id}`)).toBeNull();
});

test("a failed read says so where a notice's link lands, and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  show("/owner/horses/pvs-h1#provider-visits");
  expect(await screen.findByTestId("owner-provider-visits-failed")).toHaveTextContent("could not be loaded");
  serve();
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("owner-provider-visits")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-visits-failed")).toBeNull();
});

// Try again sits in the line that goes once a read succeeds, so focus goes to the panel's title.
const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed
const title = () => screen.getByText("Provider Visits");

test("Try again where a notice's link lands: a read that fails again leaves focus on it; once the visits show, it is on the title", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error"));
  show("/owner/horses/pvs-h1#provider-visits");
  await screen.findByTestId("owner-provider-visits-failed");
  press(screen.getByText("Try again"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(settle);
  expect(screen.getByText("Try again")).toHaveFocus();
  serve();
  press(screen.getByText("Try again"));
  expect(await screen.findByTestId("owner-provider-visits")).toBeInTheDocument();
  expect(title()).toHaveFocus();
});

test("Try again: a render while its read is out does not stop focus going to the title once the line goes", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  const view = show("/owner/horses/pvs-h1#provider-visits");
  await screen.findByTestId("owner-provider-visits-failed");
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  press(screen.getByText("Try again"));
  view.rerender(<MemoryRouter initialEntries={["/owner/horses/pvs-h1#provider-visits"]}><OwnerProviderVisitsPanel horseId={HORSE} onProviders={() => {}} /></MemoryRouter>);
  expect(screen.getByText("Try again")).toHaveFocus();
  await act(async () => { answer({ data: routes.owner_visits }); });
  expect(title()).toHaveFocus();
});

test("Try again on a page that may be out of date: once the read succeeds, focus is on the title, unless it has gone elsewhere", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-stale");
  press(within(screen.getByTestId("owner-visits-stale")).getByText("Try again"));
  await waitFor(() => expect(screen.queryByTestId("owner-visits-stale")).toBeNull());
  expect(title()).toHaveFocus();

  let answer;
  api.post.mockResolvedValueOnce({ data: routes.share });
  fireEvent.click(screen.getByTestId(`owner-visit-share-${shareable.id}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-stale");
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  press(within(screen.getByTestId("owner-visits-stale")).getByText("Try again"));
  const elsewhere = screen.getAllByRole("button").find((button) => !screen.getByTestId("owner-visits-stale").contains(button));
  elsewhere.focus();
  await act(async () => { answer({ data: routes.owner_visits }); });
  expect(screen.queryByTestId("owner-visits-stale")).toBeNull();
  expect(elsewhere).toHaveFocus();
});

test("Try again whose read fails again: a later read that clears the line leaves focus where it is", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-stale");
  const reads = api.get.mock.calls.length;
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  const again = within(screen.getByTestId("owner-visits-stale")).getByText("Try again");
  press(again);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(reads + 1));
  await act(settle);
  expect(again).toHaveFocus();
  act(() => again.blur());   // a click on the page's text: focus is on the page
  // Share again, by mouse clicks that take no focus (as in Safari); its read clears the line.
  api.post.mockResolvedValueOnce({ data: routes.share });
  fireEvent.click(screen.getByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(screen.queryByTestId("owner-visits-stale")).toBeNull());
  expect(document.body).toHaveFocus();
  expect(title()).not.toHaveFocus();
});

test("a retry of the same approval reuses its id", async () => {
  serve();
  api.post.mockRejectedValue(new Error("Network Error"));
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  for (const times of [1, 2]) {
    fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(times));
    await waitFor(() => expect(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`)).not.toBeDisabled());
  }
  expect(api.post.mock.calls[0][1].operation_id).toBe(api.post.mock.calls[1][1].operation_id);
});

test("a newer result gets its own approval id", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, { code: "provider_visit_share_version_mismatch", message: "That is not this horse's latest result. Review the latest one." })).mockResolvedValueOnce({ data: routes.share });
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  serve({ items: [{ ...shareable, result: { ...shareable.result, version: shareable.result.version + 1 } }] });
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByText(/latest result/);
  await waitFor(() => expect(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`)).not.toBeDisabled());
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].result_version).toBe(shareable.result.version + 1);
  expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test("stopping sends to the withdraw route and shows what is true now", async () => {
  serve(withChoice({ shared: true, can_share: false, can_withdraw: true }));
  api.post.mockResolvedValueOnce({ data: routes.share });
  show();
  const stop = await screen.findByTestId(`owner-visit-stop-${shareable.id}`);
  serve(withChoice({ shared: false, can_share: true, can_withdraw: false }));
  fireEvent.click(stop);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(`${SHARE}/withdraw`, {}, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Sharing stopped."));
  expect(await screen.findByTestId(`owner-visit-share-${shareable.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-visit-shared-${shareable.id}`)).toBeNull();
});

test("offers nothing the server didn't: a minor reads, and doesn't decide", async () => {
  serve(withChoice({ shared: false, can_share: false, can_withdraw: false, on_hold: false }));
  show();
  await screen.findByTestId(`owner-visit-${shareable.id}`);
  expect(screen.queryByTestId(`owner-visit-share-${shareable.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-visit-stop-${shareable.id}`)).toBeNull();
});

test("a reader with no word_share at all gets no controls", async () => {
  serve(routes.staff_visits);
  show();
  const row = await screen.findByTestId(`owner-visit-${routes.staff_visits.items[0].id}`);
  expect(within(row).queryByRole("button")).toBeNull();
});

test("a refusal shows the server's words beside the visit and reloads; a transport message never shows", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, { code: "x", message: "That is not this horse's latest result. Review the latest one." }));
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  const before = api.get.mock.calls.length;
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  const row = screen.getByTestId(`owner-visit-${shareable.id}`);
  expect(await within(row).findByTestId("owner-visits-notice")).toHaveTextContent("latest result");
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
  api.post.mockRejectedValueOnce(refused(500, undefined));
  await waitFor(() => expect(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`)).not.toBeDisabled());
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(screen.getByTestId("owner-visits-notice")).toHaveTextContent("That could not be saved."));
  expect(screen.getByTestId("owner-visits-notice")).not.toHaveTextContent("status code");
});

test("not now clears a refusal", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(500, undefined));
  show();
  fireEvent.click(await screen.findByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await screen.findByTestId("owner-visits-notice");
  await waitFor(() => expect(screen.getByText("Not now")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Not now"));
  expect(screen.queryByTestId("owner-visits-notice")).toBeNull();
});

test("a notice's link lands on the panel", async () => {
  const scroll = window.HTMLElement.prototype.scrollIntoView;
  serve();
  show("/owner/horses/pvs-h1#provider-visits");
  await screen.findByTestId("owner-provider-visits");
  await waitFor(() => expect(scroll).toHaveBeenCalled());
  scroll.mockClear();
  const other = show("/owner/horses/pvs-h1");
  await within(other.container).findByTestId("owner-provider-visits");
  expect(scroll).not.toHaveBeenCalled();
});

test("a reply for someone who has since changed is dropped", async () => {
  let reply;
  api.get.mockReturnValueOnce(new Promise((resolve) => { reply = resolve; }));
  const { container } = show();
  mockCurrent = false;
  await act(async () => { reply({ data: routes.owner_visits }); await settle(); });
  expect(container).toBeEmptyDOMElement();
});

// Founder 14a: with visit_attribution on, each visit names who made it and their practice, as recorded then, and says
// plainly when either wasn't recorded (the recorded row has no practice: the vet has no business name).
const attributed = routes.owner_visits_attributed.items[0];

test.each([
  [{}, `${attributed.attribution.name} · Practice not recorded`],
  [{ attribution: { name: "Dr Rowe", practice: "Hill Vets" } }, "Dr Rowe · Hill Vets"],
  [{ attribution: { name: null, practice: null } }, "Provider not recorded · Practice not recorded"],
])("a visit names who made it and their practice (%o)", async (over, said) => {
  serve({ items: [{ ...attributed, ...over }] });
  show();
  const row = await screen.findByTestId(`owner-visit-${attributed.id}`);
  expect(row).toHaveTextContent(said);
});

test("without the switch a visit reads as it always has", async () => {
  const { attribution, ...plain } = attributed;
  serve({ items: [{ ...plain, provider_name: "Pvs-Vet" }] });
  show();
  const row = await screen.findByTestId(`owner-visit-${attributed.id}`);
  expect(row).toHaveTextContent("Pvs-Vet");
  expect(row).not.toHaveTextContent("not recorded");
});

test("a virtual visit says so to the owner side", async () => {
  serve({ items: [{ ...items[0], visit_mode: "virtual" }] });
  show();
  expect(await screen.findByTestId(`owner-visit-${items[0].id}`)).toHaveTextContent("Virtual");
});

test("FF-06-R008-B: the owner side may ask the provider to correct a recorded result, and nothing else", async () => {
  api.get.mockImplementation((url) => (url === `/horses/${HORSE}/clinical-correction-requests`
    ? Promise.resolve({ data: { can_ask: true, requests: [] } }) : Promise.resolve({ data: routes.owner_visits })));
  render(<MemoryRouter initialEntries={["/owner/horses/pvs-h1"]}><ClinicalAskProvider horseId={HORSE}>
    <OwnerProviderVisitsPanel horseId={HORSE} /></ClinicalAskProvider></MemoryRouter>);
  const recorded = items.find((row) => row.result);
  expect(await screen.findByTestId(`correction-ask-${recorded.id}`)).toHaveTextContent("Ask for a correction");
  expect(screen.queryByTestId(`correction-ask-${planned.id}`)).toBeNull();   // nothing recorded to ask about
});

test("FF-46-R002: the panel tells the page the providers on this horse's visits, once each; none while the read is off", async () => {
  const onProviders = jest.fn();
  const withProviders = () => render(<MemoryRouter initialEntries={["/owner/horses/pvs-h1"]}><OwnerProviderVisitsPanel horseId={HORSE} onProviders={onProviders} /></MemoryRouter>);
  api.get.mockImplementation((url) => (url === URL_READ ? Promise.resolve({ data: routes.owner_visits }) : Promise.reject(refused(404, "Not found"))));
  const on = withProviders();
  await screen.findByTestId(`owner-visit-${shareable.id}`);
  await waitFor(() => expect(onProviders).toHaveBeenLastCalledWith([{ id: items[0].provider_user_id, name: items[0].provider_name }]));
  on.unmount();

  onProviders.mockClear();
  api.get.mockImplementation(() => Promise.reject(refused(404, "Not found")));
  withProviders();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(URL_READ, mockConfig));
  await settle();
  expect(onProviders).toHaveBeenCalled();
  expect(onProviders.mock.calls.every(([providers]) => Array.isArray(providers) && providers.length === 0)).toBe(true);
});

test("FF-46-R002: a new callback on a later render reports nothing more; the next read does", async () => {
  const told = [];
  api.get.mockImplementation((url) => (url === URL_READ ? Promise.resolve({ data: routes.owner_visits }) : Promise.reject(refused(404, "Not found"))));
  const view = (tag) => <MemoryRouter initialEntries={["/owner/horses/pvs-h1"]}><OwnerProviderVisitsPanel horseId={HORSE} onProviders={(providers) => told.push([tag, providers.length])} /></MemoryRouter>;
  const { rerender } = render(view("first"));
  await screen.findByTestId(`owner-visit-${shareable.id}`);
  await waitFor(() => expect(told.at(-1)).toEqual(["first", 1]));
  const before = told.length;
  rerender(view("second"));   // an inline callback, new on each render
  await settle();
  expect(told.length).toBe(before);
  // The next read (after a share) reports to the latest render's callback.
  api.get.mockImplementation((url) => (url === URL_READ ? Promise.resolve({ data: routes.owner_visits_shared }) : Promise.reject(refused(404, "Not found"))));
  api.post.mockResolvedValueOnce({ data: routes.share });
  fireEvent.click(screen.getByTestId(`owner-visit-share-${shareable.id}`));
  fireEvent.click(screen.getByTestId(`owner-visit-share-yes-${shareable.id}`));
  await waitFor(() => expect(told.at(-1)).toEqual(["second", 1]));
  expect(told.slice(before - 1).map(([tag]) => tag)).toEqual(["first", "second"]);
});
