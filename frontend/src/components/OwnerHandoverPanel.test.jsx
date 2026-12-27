// FF-46-R009 part C: the owner's handover panel, against what the real route returns
// (pages/__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import OwnerHandoverPanel, { closesAt } from "./OwnerHandoverPanel";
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
const row = routes.owner_handovers.items.find((item) => item.horse_id === HORSE);
const decided = routes.owner_handovers_decided.items.find((item) => item.status === "accepted");
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const serve = (body = routes.owner_handovers) => api.get.mockResolvedValue({ data: body });
const withRow = (over) => ({ items: [{ ...row, ...over }] });
const show = (entry = `/owner/horses/${HORSE}`, horseId = HORSE) => render(<MemoryRouter initialEntries={[entry]}><OwnerHandoverPanel horseId={horseId} /></MemoryRouter>);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const LANDING = `/owner/horses/${HORSE}#provider-handover`;

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); mockCurrent = true; window.HTMLElement.prototype.scrollIntoView = jest.fn(); });
afterEach(() => { delete window.HTMLElement.prototype.scrollIntoView; });

test("stays away while the switch is off, on a refusal, on a blip, or with nothing for this horse", async () => {
  for (const failure of [refused(404), refused(403), new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
  serve();
  const { container } = show("/owner/horses/another", "another");
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("shows only this horse's handover, and everything accepting would and wouldn't give", async () => {
  serve();
  show();
  const shown = await screen.findByTestId(`owner-handover-${row.id}`);
  expect(screen.getAllByTestId(/^owner-handover-terms-/)).toHaveLength(1);
  expect(shown).toHaveTextContent(`${row.predecessor_name} is handing over to ${row.successor_name}`);
  expect(shown).toHaveTextContent(row.note);
  for (const line of [...row.successor_gets, ...row.successor_does_not_get]) expect(shown).toHaveTextContent(line);
  expect(shown).toHaveTextContent("This access has no end date. Whoever accepts can end it later under Ledger Access on this page.");
  expect(shown).toHaveTextContent("own access is set to end on");
  expect(shown).toHaveTextContent("whether or not this is accepted.");
  expect(shown).toHaveTextContent("This access hides nothing extra.");
  expect(shown).toHaveTextContent("One decision stands for every owner, and the others who can decide are told.");
  expect(api.get.mock.calls[0][1].params).toEqual({ horse_id: HORSE });   // one horse's, read on every view of its page
});

test("says what stays hidden from the successor, when anything does", async () => {
  serve(withRow({ grant_terms: { ...row.grant_terms, hidden: ["Owner identity", "Emergency contacts"] } }));
  show();
  expect(await screen.findByTestId(`owner-handover-terms-${row.id}`)).toHaveTextContent("This access hides: Owner identity, Emergency contacts. Access they already hold isn't changed.");
});

test("says when the deadline closes in the reader's own time, not a day late", async () => {
  const closes = "2026-12-19T00:00:00+00:00";
  const local = jest.spyOn(Date.prototype, "toLocaleString");
  const inChicago = new Date(closes).toLocaleString("en-US", { timeZone: "America/Chicago", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  expect(inChicago).toBe("Dec 18, 2026, 6:00 PM");   // the reader's zone decides the day: this instant is the 18th in Chicago
  serve(withRow({ expires_at: closes }));
  show();
  expect(await screen.findByTestId(`owner-handover-terms-${row.id}`)).toHaveTextContent(`If nobody decides by ${closesAt(closes)}, it expires`);
  expect(local.mock.calls.some(([, options]) => options?.hour === "numeric" && !options.timeZone)).toBe(true);   // a moment, in the reader's zone
  local.mockRestore();
});

test("doesn't say when the old provider's access will end unless the server does", async () => {
  serve(withRow({ access_ends_on: null }));
  show();
  expect(await screen.findByTestId(`owner-handover-terms-${row.id}`)).not.toHaveTextContent("set to end on");
});

test("asks before accepting, sends the decision once, then shows what is true now", async () => {
  serve();
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId(`owner-handover-confirm-${row.id}`)).toHaveTextContent(`gets this access to ${row.horse_name} now, on the terms above.`);
  serve(withRow({ status: "accepted", can_decide: false, decided_by_name: "Pvs-Owner", decided_at: "2026-11-05T08:00:00+00:00" }));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Handover accepted."));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe(`/me/succession-requests/${row.id}/decision`);
  expect(api.post.mock.calls[0][1]).toEqual({ decision: "accept" });
  expect(api.post.mock.calls[0][2]).toBe(mockConfig);
  expect(await screen.findByTestId(`owner-handover-decided-${row.id}`)).toHaveTextContent("Accepted by Pvs-Owner on");
  expect(screen.queryByTestId(`owner-handover-accept-${row.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-terms-${row.id}`)).toBeNull();
});

test("the page hears of a decision and of someone else's, and not of a failure", async () => {
  const onDecided = jest.fn();
  serve();
  api.post.mockRejectedValueOnce(refused(503, "Try again shortly.")).mockRejectedValueOnce(refused(409, "This request is no longer waiting for you.")).mockResolvedValueOnce({ data: {} });
  render(<MemoryRouter><OwnerHandoverPanel horseId={HORSE} onDecided={onDecided} /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await screen.findByTestId("owner-handover-notice");
  expect(onDecided).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(onDecided).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByTestId(`owner-handover-yes-${row.id}`)).not.toBeDisabled());
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(onDecided).toHaveBeenCalledTimes(2));
});

test("declining asks too, and says they can still be granted access", async () => {
  serve();
  api.post.mockResolvedValue({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-decline-${row.id}`));
  expect(screen.getByTestId(`owner-handover-confirm-${row.id}`)).toHaveTextContent("You can still grant them access yourself under Ledger Access.");
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Handover declined."));
  expect(api.post.mock.calls[0][1]).toEqual({ decision: "decline" });
});

test("not now closes the question and clears a refusal, with nothing sent", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(503, "Try again shortly."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await screen.findByTestId("owner-handover-notice");
  fireEvent.click(screen.getByText("Not Now"));
  expect(screen.queryByTestId("owner-handover-notice")).toBeNull();
  expect(screen.queryByTestId(`owner-handover-confirm-${row.id}`)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("someone who can't answer gets the server's reason and no buttons", async () => {
  const reason = "A minor owner does not decide a provider handover. Ask your guardian. It expires if it is not decided.";
  serve(withRow({ can_decide: false, can_accept: false, cannot_decide_reason: reason }));
  show();
  expect(await screen.findByTestId(`owner-handover-why-${row.id}`)).toHaveTextContent(reason);
  expect(screen.queryByTestId(`owner-handover-accept-${row.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-decline-${row.id}`)).toBeNull();
  expect(screen.getByTestId(`owner-handover-terms-${row.id}`)).toBeInTheDocument();   // they read what's being asked
});

test("an accept the server would refuse isn't offered, and declining still is, with no promise of access", async () => {
  const reason = "The departing provider no longer has access to this horse; grant the new provider directly if you want them.";
  serve(withRow({ can_accept: false, cannot_accept_reason: reason, access_ends_on: null }));
  api.post.mockResolvedValue({ data: {} });
  show();
  expect(await screen.findByTestId(`owner-handover-why-${row.id}`)).toHaveTextContent(reason);
  expect(screen.queryByTestId(`owner-handover-accept-${row.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-terms-${row.id}`)).toBeNull();
  fireEvent.click(screen.getByTestId(`owner-handover-decline-${row.id}`));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Handover declined."));
});

test("an open accept closes when accepting stops being on offer, and an open decline doesn't", async () => {
  const other = { ...row, id: "pvs-other" };
  const both = (over) => ({ items: [{ ...row, ...over }, other] });
  serve(both({}));
  api.post.mockRejectedValueOnce(refused(409, "This handover is taking effect now. Try again in a minute."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  serve(both({ can_accept: false, cannot_accept_reason: "This handover is taking effect now. Try again in a minute." }));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(screen.queryByTestId(`owner-handover-confirm-${row.id}`)).toBeNull());
});

test("an open decline stays open when accepting stops being on offer", async () => {
  const other = { ...row, id: "pvs-other" };
  const both = (over) => ({ items: [{ ...row, ...over }, other] });
  serve(both({}));
  api.post.mockRejectedValueOnce(refused(503, "Try again shortly."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-decline-${row.id}`));
  fireEvent.click(screen.getByTestId("owner-handover-accept-pvs-other"));
  serve(both({ can_accept: false, cannot_accept_reason: "Not now." }));
  api.post.mockReset();
  api.post.mockRejectedValueOnce(refused(409, "Reload it."));
  fireEvent.click(screen.getByTestId("owner-handover-yes-pvs-other"));
  await screen.findByTestId(`owner-handover-why-${row.id}`);
  await act(async () => { await settle(); });   // the effect that would close it has run
  expect(screen.getByTestId(`owner-handover-confirm-${row.id}`)).toHaveTextContent("won't get access");
});

test("a closed handover reads as past, not as something still happening", async () => {
  serve(withRow({ status: "withdrawn", can_decide: false, can_accept: false }));
  show();
  const shown = await screen.findByTestId(`owner-handover-${row.id}`);
  expect(shown).toHaveTextContent(`Handover from ${row.predecessor_name} to ${row.successor_name}`);
  expect(shown).not.toHaveTextContent("is handing over");
});

test("a decision the server has moved on from shows its words and reloads", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This request is no longer waiting for you."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  serve(withRow({ status: "accepted", can_decide: false, decided_by_name: "Co-Owner", decided_at: "2026-11-05T08:00:00+00:00" }));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  expect(await screen.findByTestId("owner-handover-notice")).toHaveTextContent("This request is no longer waiting for you.");
  expect(await screen.findByTestId(`owner-handover-decided-${row.id}`)).toHaveTextContent("Accepted by Co-Owner");
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.queryByTestId(`owner-handover-confirm-${row.id}`)).toBeNull();
});

test("a transport message never shows", async () => {
  serve();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  expect(await screen.findByTestId("owner-handover-notice")).toHaveTextContent("That could not be saved. Try again.");
  expect(api.get).toHaveBeenCalledTimes(1);   // nothing says the page is out of date
});

test("a question closed by the offer ending stays closed when the offer comes back", async () => {
  const other = { ...row, id: "pvs-other" };
  const both = (over) => ({ items: [{ ...row, ...over }, other] });
  serve(both({}));
  api.post.mockRejectedValueOnce(refused(409, "Reload it and try again."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  serve(both({ can_decide: false }));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  await waitFor(() => expect(screen.queryByTestId(`owner-handover-confirm-${row.id}`)).toBeNull());
  serve(both({}));   // the other handover's answer reloads the panel with this one on offer again
  api.post.mockResolvedValueOnce({ data: {} });
  fireEvent.click(screen.getByTestId("owner-handover-decline-pvs-other"));
  fireEvent.click(screen.getByTestId("owner-handover-yes-pvs-other"));
  expect(await screen.findByTestId(`owner-handover-accept-${row.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-handover-confirm-${row.id}`)).toBeNull();
});

test("a decided handover reads as what the real route returns, with no choice and no terms", async () => {
  serve(routes.owner_handovers_decided);
  show(`/owner/horses/${decided.horse_id}`, decided.horse_id);
  expect(await screen.findByTestId(`owner-handover-decided-${decided.id}`)).toHaveTextContent(`Accepted by ${decided.decided_by_name} on`);
  expect(screen.queryByTestId(`owner-handover-accept-${decided.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-terms-${decided.id}`)).toBeNull();
});

test("the day of a decision is the reader's own, not the instant's in UTC", async () => {
  const local = jest.spyOn(Date.prototype, "toLocaleDateString").mockReturnValue("Nov 4, 2026");   // a reader west of UTC, on any machine
  serve(withRow({ status: "accepted", can_decide: false, can_accept: false, decided_by_name: "Co-Owner", decided_at: "2026-11-05T03:00:00+00:00" }));
  show();
  expect(await screen.findByTestId(`owner-handover-decided-${row.id}`)).toHaveTextContent("Accepted by Co-Owner on Nov 4, 2026.");
  expect(local.mock.calls.every(([, options]) => !options?.timeZone)).toBe(true);
  local.mockRestore();
});

test("declining doesn't offer a grant the account can't hold", async () => {
  serve(withRow({ can_accept: false, cannot_accept_reason: "The successor's account cannot hold provider access." }));
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-decline-${row.id}`));
  expect(screen.getByTestId(`owner-handover-confirm-${row.id}`)).not.toHaveTextContent("grant them access");
});

test("what's waiting comes before what's decided", async () => {
  serve({ items: [{ ...row, id: "pvs-old", status: "declined", can_decide: false }, row] });
  show();
  await screen.findByTestId(`owner-handover-${row.id}`);
  expect(Array.from(document.querySelectorAll("#provider-handover > ul > li")).map((node) => node.dataset.testid))
    .toEqual([`owner-handover-${row.id}`, "owner-handover-pvs-old"]);
});

test("every state has words of its own", async () => {
  for (const [status, label] of [["withdrawn", "No longer open"], ["expired", "Expired"], ["accepting", "Being accepted"], ["declined", "Declined"]]) {
    serve(withRow({ status, can_decide: false }));
    const { unmount } = show();
    expect(await screen.findByTestId(`owner-handover-${row.id}`)).toHaveTextContent(label);
    unmount();
  }
});

test("a notice's link lands on the panel, and reads again from the same page", async () => {
  const Bell = () => { const go = useNavigate(); return <button type="button" onClick={() => go(LANDING)}>Bell</button>; };
  serve();
  render(<MemoryRouter initialEntries={[LANDING]}><Bell /><OwnerHandoverPanel horseId={HORSE} /></MemoryRouter>);
  await screen.findByTestId(`owner-handover-${row.id}`);
  await waitFor(() => expect(window.HTMLElement.prototype.scrollIntoView).toHaveBeenCalledTimes(1));
  serve(withRow({ status: "accepted", can_decide: false }));
  fireEvent.click(screen.getByText("Bell"));
  await waitFor(() => expect(screen.getByTestId(`owner-handover-${row.id}`)).toHaveTextContent("Accepted"));
  expect(api.get).toHaveBeenCalledTimes(2);
  await waitFor(() => expect(window.HTMLElement.prototype.scrollIntoView).toHaveBeenCalledTimes(2));
});

test("a failed read says so where a notice's link lands, and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  show(LANDING);
  expect(await screen.findByTestId("owner-handover-failed")).toHaveTextContent("could not be loaded");
  serve();
  fireEvent.click(screen.getByText("Try Again"));
  expect(await screen.findByTestId("owner-handover")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-handover-failed")).toBeNull();
});

test("a read that fails after a decision says the page may be out of date", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-accept-${row.id}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-handover-yes-${row.id}`));
  expect(await screen.findByTestId("owner-handover-stale")).toHaveTextContent("out of date");
  fireEvent.click(screen.getByText("Try Again"));
  await waitFor(() => expect(screen.queryByTestId("owner-handover-stale")).toBeNull());
});

test("a reply for someone who has since changed is dropped", async () => {
  let reply;
  api.get.mockReturnValueOnce(new Promise((resolve) => { reply = resolve; }));
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  mockCurrent = false;
  await act(async () => { reply({ data: routes.owner_handovers }); await settle(); });
  expect(container).toBeEmptyDOMElement();
});

// Founder, 8 Nov 2026: a provider may leave without naming anyone; the owner side names one, now or later.
const unnamedRow = routes.owner_handovers_unnamed.items[0];
const found = routes.owner_provider_lookup;
const unnamed = (over = {}) => ({ items: [{ ...unnamedRow, ...over }] });

test("a provider leaving without naming anyone asks the owner to name one, now or later", async () => {
  serve(unnamed());
  show();
  const item = await screen.findByTestId(`owner-handover-${unnamedRow.id}`);
  expect(item).toHaveTextContent(`${unnamedRow.predecessor_name} is leaving`);
  expect(item).toHaveTextContent(`They haven't named anyone to take over ${unnamedRow.horse_name}. You can name a provider, now or later.`);
  expect(item).toHaveTextContent("No provider named yet");
  expect(screen.getByTestId(`owner-handover-name-${unnamedRow.id}`)).toBeInTheDocument();
  expect(screen.getByTestId(`owner-handover-later-${unnamedRow.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`owner-handover-accept-${unnamedRow.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-decline-${unnamedRow.id}`)).toBeNull();
  expect(item).not.toHaveTextContent("expires");                                  // nothing named expires
});

// Lead, 9 Nov 2026: a provider who names a co-owner (or the only person deciding) still leaves, and the horse isn't
// handed to them; the page says so, as the notice does, instead of "they haven't named anyone".
const notHandedRow = routes.owner_handovers_not_handed.items[0];
const notHanded = (over = {}) => ({ items: [{ ...notHandedRow, ...over }] });

test.each([
  [{}, `They named a co-owner of ${notHandedRow.horse_name}, so it isn't handed to them. You can name a provider, now or later.`],
  [{ named_you: true }, `They named you, and you own ${notHandedRow.horse_name}, so it isn't handed to you.`],
  [{ named_you: true, not_handed_as: "decider" }, `They named you, and you decide for ${notHandedRow.horse_name}, so it isn't handed to you.`],
  [{ not_handed_as: "decider" }, `They named someone who decides for ${notHandedRow.horse_name}, so it isn't handed to them.`],   // the minor owner
])("a handover that names someone it isn't handed to says so (%o)", async (over, said) => {
  serve(notHanded(over));
  show();
  const item = await screen.findByTestId(`owner-handover-${notHandedRow.id}`);
  expect(screen.getByTestId(`owner-handover-unnamed-${notHandedRow.id}`)).toHaveTextContent(said);
  expect(item).not.toHaveTextContent("haven't named anyone");
  expect(screen.getByTestId(`owner-handover-name-${notHandedRow.id}`)).toBeInTheDocument();
});

test("naming finds the provider by email, shows their name and what they get, and names them only on yes", async () => {
  const onDecided = jest.fn();
  serve(unnamed());
  render(<MemoryRouter initialEntries={[`/owner/horses/${HORSE}`]}><OwnerHandoverPanel horseId={HORSE} onDecided={onDecided} /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId(`owner-handover-name-${unnamedRow.id}`));
  fireEvent.change(screen.getByLabelText("The provider's email"), { target: { value: " vet@example.invalid " } });
  api.post.mockResolvedValueOnce({ data: found });
  fireEvent.click(screen.getByTestId(`owner-handover-find-go-${unnamedRow.id}`));
  const ask = await screen.findByTestId(`owner-handover-confirm-${unnamedRow.id}`);
  expect(api.post).toHaveBeenLastCalledWith(`/me/succession-requests/${unnamedRow.id}/provider`, { email: "vet@example.invalid" }, mockConfig);
  expect(ask).toHaveTextContent(`Name ${found.name} for ${unnamedRow.horse_name}?`);
  for (const line of [...unnamedRow.successor_gets, ...unnamedRow.successor_does_not_get]) expect(ask).toHaveTextContent(line);
  expect(ask).toHaveTextContent("This access hides nothing extra.");
  expect(api.post).toHaveBeenCalledTimes(1);                                     // nothing named yet
  api.post.mockResolvedValueOnce({ data: {} });
  serve({ items: [] });
  fireEvent.click(screen.getByTestId(`owner-handover-name-yes-${unnamedRow.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(`${found.name} now has access to ${unnamedRow.horse_name}.`));
  expect(api.post).toHaveBeenLastCalledWith(`/me/succession-requests/${unnamedRow.id}/name`, { provider_user_id: found.user_id }, mockConfig);
  expect(onDecided).toHaveBeenCalledTimes(1);
});

test("a lookup the server refuses says why beside the field, and nothing is named", async () => {
  serve(unnamed());
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-name-${unnamedRow.id}`));
  fireEvent.change(screen.getByLabelText("The provider's email"), { target: { value: "nobody@example.invalid" } });
  api.post.mockRejectedValueOnce(refused(404, "No provider with a current account uses that email."));
  fireEvent.click(screen.getByTestId(`owner-handover-find-go-${unnamedRow.id}`));
  expect(await screen.findByTestId(`owner-handover-find-why-${unnamedRow.id}`)).toHaveTextContent("No provider with a current account uses that email.");
  expect(screen.queryByTestId(`owner-handover-confirm-${unnamedRow.id}`)).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an earlier lookup that answers after the email changed is dropped", async () => {
  serve(unnamed());
  show();
  fireEvent.click(await screen.findByTestId(`owner-handover-name-${unnamedRow.id}`));
  fireEvent.change(screen.getByLabelText("The provider's email"), { target: { value: "first@example.invalid" } });
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  fireEvent.click(screen.getByTestId(`owner-handover-find-go-${unnamedRow.id}`));
  fireEvent.change(screen.getByLabelText("The provider's email"), { target: { value: "second@example.invalid" } });
  await act(async () => { answer({ data: found }); await settle(); });
  expect(screen.queryByTestId(`owner-handover-confirm-${unnamedRow.id}`)).toBeNull();
});

test("later stops asking this reader, and they can still name one", async () => {
  serve(unnamed());
  show();
  api.post.mockResolvedValueOnce({ data: {} });
  serve(unnamed());
  fireEvent.click(await screen.findByTestId(`owner-handover-later-${unnamedRow.id}`));
  serve(unnamed({ chose_later: true }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("We won't ask you about this again."));
  expect(api.post).toHaveBeenCalledWith(`/me/succession-requests/${unnamedRow.id}/later`, {}, mockConfig);
  expect(await screen.findByTestId(`owner-handover-later-note-${unnamedRow.id}`)).toHaveTextContent("You chose to name one later.");
  expect(screen.queryByTestId(`owner-handover-later-${unnamedRow.id}`)).toBeNull();
  expect(screen.getByTestId(`owner-handover-name-${unnamedRow.id}`)).toBeInTheDocument();
});

test("when naming isn't open to this reader, the row says why and offers nothing", async () => {
  serve(unnamed({ can_name: false, can_decide: false, cannot_decide_reason: "A minor owner doesn't name a provider. Ask your guardian." }));
  show();
  expect(await screen.findByTestId(`owner-handover-why-${unnamedRow.id}`)).toHaveTextContent("Ask your guardian.");
  expect(screen.getByTestId(`owner-handover-unnamed-${unnamedRow.id}`)).not.toHaveTextContent("You can name");   // no promise beside the refusal
  expect(screen.queryByTestId(`owner-handover-name-${unnamedRow.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-later-${unnamedRow.id}`)).toBeNull();
});


test("when naming is held for now, the owner can still choose later, and no end date is claimed", async () => {
  serve(unnamed({ can_name: false, cannot_name_reason: "Naming a provider for this horse isn't available right now.", access_ends_on: null }));
  show();
  expect(await screen.findByTestId(`owner-handover-why-${unnamedRow.id}`)).toHaveTextContent("isn't available right now");
  expect(screen.queryByTestId(`owner-handover-name-${unnamedRow.id}`)).toBeNull();
  expect(screen.getByTestId(`owner-handover-later-${unnamedRow.id}`)).toBeInTheDocument();
  expect(screen.getByTestId(`owner-handover-unnamed-${unnamedRow.id}`)).not.toHaveTextContent("set to end");
});


test("a reader who chose later while naming is held sees that, and nothing to press", async () => {
  serve(unnamed({ can_name: false, chose_later: true, cannot_name_reason: "Naming a provider for this horse isn't available right now.", access_ends_on: null }));
  show();
  expect(await screen.findByTestId(`owner-handover-later-note-${unnamedRow.id}`)).toHaveTextContent("You chose to name one later.");
  expect(screen.queryByTestId(`owner-handover-name-${unnamedRow.id}`)).toBeNull();
  expect(screen.queryByTestId(`owner-handover-later-${unnamedRow.id}`)).toBeNull();
});

// The button gives a missing name capitals; the question above it is a sentence and keeps its own.
test.each([["no name", "", "This Provider", "this provider"], ["a stored name", "dr. van der Berg", "dr. van der Berg", "dr. van der Berg"]])(
  "a provider with %s is named on the button", async (_case, name, onButton, inSentence) => {
    serve(unnamed());
    render(<MemoryRouter initialEntries={[`/owner/horses/${HORSE}`]}><OwnerHandoverPanel horseId={HORSE} /></MemoryRouter>);
    fireEvent.click(await screen.findByTestId(`owner-handover-name-${unnamedRow.id}`));
    fireEvent.change(screen.getByLabelText("The provider's email"), { target: { value: "vet@example.invalid" } });
    api.post.mockResolvedValueOnce({ data: { ...found, name } });
    fireEvent.click(screen.getByTestId(`owner-handover-find-go-${unnamedRow.id}`));
    const ask = await screen.findByTestId(`owner-handover-confirm-${unnamedRow.id}`);
    expect(screen.getByTestId(`owner-handover-name-yes-${unnamedRow.id}`).textContent).toBe(`Yes, Name ${onButton}`);
    expect(ask).toHaveTextContent(`Name ${inSentence} for ${unnamedRow.horse_name}?`);
  });
