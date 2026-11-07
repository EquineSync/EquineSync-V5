// FF-46-R009 part A: the owner's panel for a provider inactive for a year, against what the real route returns
// (pages/__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import OwnerDormantProvidersPanel from "./OwnerDormantProvidersPanel";
import routes from "../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockConfig = {};
let mockCurrent = true;
const mockContext = { capture: () => () => mockCurrent, requestConfig: mockConfig };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const HORSE = "pvs-h1";
const LANDING = `/owner/horses/${HORSE}#provider-dormant`;
const item = routes.dormant_providers.items[0];
const ID = item.provider_user_id;
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const serve = (body = routes.dormant_providers) => api.get.mockResolvedValue({ data: body });
const withHorses = (names) => ({ items: [{ ...item, horses: names.map((horse_name, n) => ({ ...item.horses[0], horse_id: `h${n}`, horse_name })) }] });
const show = (onEnded, entry = `/owner/horses/${HORSE}`) => render(<MemoryRouter initialEntries={[entry]}><OwnerDormantProvidersPanel horseId={HORSE} onEnded={onEnded} /></MemoryRouter>);
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); mockCurrent = true; window.HTMLElement.prototype.scrollIntoView = jest.fn(); });
afterEach(() => { delete window.HTMLElement.prototype.scrollIntoView; });

test("stays away while the switch is off, on a refusal, on a blip, or with no one inactive", async () => {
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

test("reads this horse's and names the provider and the horse", async () => {
  serve();
  show();
  const row = await screen.findByTestId(`owner-dormant-${ID}`);
  expect(row).toHaveTextContent(`${item.provider_name} hasn't used EquineSync for a year and still has access to ${item.horses[0].horse_name}.`);
  expect(row).not.toHaveTextContent("unless");   // a grant can lapse, or a co-owner end it: no promise either way
  expect(api.get.mock.calls[0][1].params).toEqual({ horse_id: HORSE });
  expect(window.HTMLElement.prototype.scrollIntoView).not.toHaveBeenCalled();   // not a notice's arrival
});

test("the server's own refusal shows beside the row", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(429, "Too many requests. Try again in a minute."));
  show();
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  fireEvent.click(screen.getByTestId(`owner-dormant-yes-${ID}`));
  expect(await screen.findByTestId("owner-dormant-notice")).toHaveTextContent("Too many requests. Try again in a minute.");
  expect(toast.error).not.toHaveBeenCalled();
});

test("an earlier read's failure isn't shown on a notice's arrival while its own read runs", async () => {
  const Bell = () => { const go = useNavigate(); return <button type="button" onClick={() => go(LANDING)}>Bell</button>; };
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  render(<MemoryRouter initialEntries={[`/owner/horses/${HORSE}`]}><Bell /><OwnerDormantProvidersPanel horseId={HORSE} /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await act(async () => { await settle(); });
  fireEvent.click(screen.getByText("Bell"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("owner-dormant-failed")).toBeNull();
  expect(window.HTMLElement.prototype.scrollIntoView).not.toHaveBeenCalled();
  await act(async () => { answer({ data: { items: [] } }); await settle(); });
  expect(screen.queryByTestId("owner-dormant-failed")).toBeNull();
  expect(window.HTMLElement.prototype.scrollIntoView).not.toHaveBeenCalled();
});

test("names every horse the one step ends, here and when asking", async () => {
  serve(withHorses(["Bella", "Comet", "Duke"]));
  show();
  expect(await screen.findByTestId(`owner-dormant-${ID}`)).toHaveTextContent("still has access to Bella, Comet and Duke.");
  fireEvent.click(screen.getByTestId(`owner-dormant-end-${ID}`));
  expect(screen.getByTestId(`owner-dormant-confirm-${ID}`)).toHaveTextContent("own access to Bella, Comet and Duke.");
});

test("an address never stands in for a name", async () => {
  serve({ items: [{ ...item, provider_name: "quiet@example.invalid" }] });
  show();
  const row = await screen.findByTestId(`owner-dormant-${ID}`);
  expect(row).toHaveTextContent("This provider hasn't used EquineSync");
  expect(row).not.toHaveTextContent("@");
});

test("asks first, says what isn't changed, ends once, then reads again", async () => {
  const onEnded = jest.fn();
  serve();
  api.post.mockResolvedValue({ data: {} });
  show(onEnded);
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  expect(api.post).not.toHaveBeenCalled();
  const ask = screen.getByTestId(`owner-dormant-confirm-${ID}`);
  expect(ask).toHaveTextContent("Access they have through a practice isn't changed.");
  expect(ask).toHaveTextContent("You can give them ledger access under Ledger access.");
  serve({ items: [] });
  fireEvent.click(screen.getByTestId(`owner-dormant-yes-${ID}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(`${item.provider_name}'s own access has ended.`));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe(`/me/dormant-providers/${ID}/revoke`);
  expect(api.post.mock.calls[0][2]).toBe(mockConfig);
  expect(onEnded).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByTestId("owner-dormant")).toBeNull());
});

test("not now closes the question with nothing sent", async () => {
  serve();
  show();
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  fireEvent.click(screen.getByText("Not now"));
  expect(screen.queryByTestId(`owner-dormant-confirm-${ID}`)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  [403, "Not found"],
  [404, "No dormant provider holds access to a horse you own or are guardian for."],
  [409, "Nothing was left to end; reload."],
])("a refusal (%i) says only that nothing was ended, whatever the server's sentence, and reads again", async (status, detail) => {
  const text = "That had already changed, so nothing was ended.";
  const onEnded = jest.fn();
  serve();
  api.post.mockRejectedValueOnce(refused(status, detail));
  show(onEnded);
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  serve({ items: [] });
  fireEvent.click(screen.getByTestId(`owner-dormant-yes-${ID}`));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(text));
  expect(toast.success).not.toHaveBeenCalled();
  expect(onEnded).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByTestId("owner-dormant")).toBeNull());
});

test("a failure keeps the question open, says so beside it, and tells the page nothing", async () => {
  const onEnded = jest.fn();
  serve();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  show(onEnded);
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  fireEvent.click(screen.getByTestId(`owner-dormant-yes-${ID}`));
  expect(await screen.findByTestId("owner-dormant-notice")).toHaveTextContent("That couldn't be confirmed. Try again.");
  expect(screen.getByTestId(`owner-dormant-confirm-${ID}`)).toBeInTheDocument();
  expect(onEnded).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("a notice's link lands on the panel, and reads again from the same page", async () => {
  const Bell = () => { const go = useNavigate(); return <button type="button" onClick={() => go(LANDING)}>Bell</button>; };
  serve();
  render(<MemoryRouter initialEntries={[LANDING]}><Bell /><OwnerDormantProvidersPanel horseId={HORSE} /></MemoryRouter>);
  await screen.findByTestId(`owner-dormant-${ID}`);
  await waitFor(() => expect(window.HTMLElement.prototype.scrollIntoView).toHaveBeenCalledTimes(1));
  serve({ items: [] });
  fireEvent.click(screen.getByText("Bell"));
  await waitFor(() => expect(screen.queryByTestId("owner-dormant")).toBeNull());
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("an earlier read that answers last doesn't overwrite the latest", async () => {
  const Bell = () => { const go = useNavigate(); return <button type="button" onClick={() => go(LANDING)}>Bell</button>; };
  let answerFirst;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answerFirst = resolve; }));
  api.get.mockResolvedValueOnce({ data: { items: [] } });
  render(<MemoryRouter initialEntries={[LANDING]}><Bell /><OwnerDormantProvidersPanel horseId={HORSE} /></MemoryRouter>);
  fireEvent.click(screen.getByText("Bell"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => { answerFirst({ data: routes.dormant_providers }); await settle(); });
  expect(screen.queryByTestId("owner-dormant")).toBeNull();
});

test("a failed read says so where a notice's link lands, and can be tried again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  show(undefined, LANDING);
  expect(await screen.findByTestId("owner-dormant-failed")).toHaveTextContent("couldn't be loaded");
  expect(window.HTMLElement.prototype.scrollIntoView).toHaveBeenCalledTimes(1);   // the notice's reader sees it
  serve();
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("owner-dormant")).toBeInTheDocument();
});

test("a read that fails after ending says the page may be out of date", async () => {
  serve();
  api.post.mockResolvedValueOnce({ data: {} });
  show();
  fireEvent.click(await screen.findByTestId(`owner-dormant-end-${ID}`));
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId(`owner-dormant-yes-${ID}`));
  expect(await screen.findByTestId("owner-dormant-stale")).toHaveTextContent("out of date");
  fireEvent.click(screen.getByText("Try again"));
  await waitFor(() => expect(screen.queryByTestId("owner-dormant-stale")).toBeNull());
});

test("a reply for someone who has since changed is dropped", async () => {
  let reply;
  api.get.mockReturnValueOnce(new Promise((resolve) => { reply = resolve; }));
  const { container } = show();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  mockCurrent = false;
  await act(async () => { reply({ data: routes.dormant_providers }); await settle(); });
  expect(container).toBeEmptyDOMElement();
});
