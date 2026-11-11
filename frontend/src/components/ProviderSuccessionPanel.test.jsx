// FF-46-R009 part C: the departing provider's panel, against what the real route returns
// (pages/__fixtures__/provider_visit_routes.json, kept true by backend/tests/test_provider_visits_screen_contract.py).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderSuccessionPanel from "./ProviderSuccessionPanel";
import routes from "../pages/__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockConfig = {};
let mockCurrent = true;
const mockContext = { capture: () => () => mockCurrent, requestConfig: mockConfig };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const item = routes.provider_succession.items[0];
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const serve = (body = routes.provider_succession) => api.get.mockResolvedValue({ data: body });
const withItem = (over) => ({ items: [{ ...item, ...over }] });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; });

test("stays away while the switch is off, on a refusal, or with no handovers", async () => {
  for (const failure of [refused(404), refused(403)]) {   // a non-404 blip shows a retry instead (covered below)
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = render(<ProviderSuccessionPanel />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
  api.get.mockResolvedValueOnce({ data: { items: [] } });
  const { container } = render(<ProviderSuccessionPanel />);
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("shows the handover, the successor, the note, and each horse's answer", async () => {
  serve();
  render(<ProviderSuccessionPanel />);
  const shown = await screen.findByTestId(`provider-succession-${item.id}`);
  expect(shown).toHaveTextContent(`You are handing over to ${item.successor_name}`);
  expect(shown).toHaveTextContent(item.note);
  for (const request of item.requests) {
    expect(screen.getByTestId(`provider-succession-request-${request.id}`)).toHaveTextContent(request.horse_name);
  }
  expect(shown).toHaveTextContent("Waiting for the owner");   // the pending horse
  expect(shown).toHaveTextContent("Accepted");                // the accepted one
  expect(api.get.mock.calls[0][0]).toBe("/service-provider/succession");
});

test("cancelling asks first, sends once, then shows what is true now", async () => {
  serve();
  api.post.mockResolvedValue({ data: { id: item.id, status: "cancelled", withdrawn: 1 } });
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId(`provider-succession-cancel-${item.id}`));
  expect(api.post).not.toHaveBeenCalled();
  const pending = item.requests.filter((request) => request.status === "pending").length;
  const ask = screen.getByTestId(`provider-succession-confirm-${item.id}`);
  expect(ask).toHaveTextContent(`${pending} request${pending === 1 ? "" : "s"} still waiting will close and can't be accepted.`);
  expect(ask).toHaveTextContent("Owners see it as no longer open.");
  expect(ask).not.toHaveTextContent("will no longer see");
  api.get.mockResolvedValueOnce({ data: withItem({ status: "cancelled" }) });   // the reload after cancelling
  fireEvent.click(screen.getByTestId(`provider-succession-cancel-yes-${item.id}`));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Handover cancelled."));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe(`/service-provider/succession/${item.id}/cancel`);
  expect(api.post.mock.calls[0][2]).toBe(mockConfig);
  await waitFor(() => expect(screen.queryByTestId(`provider-succession-cancel-${item.id}`)).toBeNull());   // no longer open
});

test("a refusal shows the server's words and reloads when out of date", async () => {
  serve();
  api.post.mockRejectedValueOnce(refused(409, "This handover is not open."));
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId(`provider-succession-cancel-${item.id}`));
  api.get.mockResolvedValueOnce({ data: withItem({ status: "cancelled" }) });
  fireEvent.click(screen.getByTestId(`provider-succession-cancel-yes-${item.id}`));
  expect(await screen.findByTestId("provider-succession-notice")).toHaveTextContent("This handover is not open.");
});

test("a transport message never shows", async () => {
  serve();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId(`provider-succession-cancel-${item.id}`));
  fireEvent.click(screen.getByTestId(`provider-succession-cancel-yes-${item.id}`));
  expect(await screen.findByTestId("provider-succession-notice")).toHaveTextContent("That could not be saved. Try again.");
  expect(api.get).toHaveBeenCalledTimes(1);   // nothing says the page is out of date
});

test("a cancelled handover doesn't say owners are deciding", async () => {
  serve({ items: [{ ...item, status: "cancelled" }] });
  render(<ProviderSuccessionPanel />);
  expect(await screen.findByTestId("provider-succession")).not.toHaveTextContent("Each horse's owner decides");
  serve();
});

test("an open handover says who decides", async () => {
  serve();
  render(<ProviderSuccessionPanel />);
  expect(await screen.findByTestId("provider-succession")).toHaveTextContent("Each horse's owner decides");
});

test("a handover that asked nobody says only that", async () => {
  serve({ items: [{ ...item, requests: [] }] });
  render(<ProviderSuccessionPanel />);
  const none = await screen.findByTestId(`provider-succession-none-${item.id}`);
  expect(none).toHaveTextContent("No owners were asked about this handover.");
  expect(none).not.toHaveTextContent("grants");
});

test("keep it closes the question with nothing sent", async () => {
  serve();
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId(`provider-succession-cancel-${item.id}`));
  fireEvent.click(screen.getByText("Keep it"));
  expect(screen.queryByTestId(`provider-succession-confirm-${item.id}`)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a cancelled handover reads as past and offers no cancel", async () => {
  api.get.mockResolvedValueOnce({ data: withItem({ status: "cancelled" }) });
  render(<ProviderSuccessionPanel />);
  const shown = await screen.findByTestId(`provider-succession-${item.id}`);
  expect(shown).toHaveTextContent(`Handover to ${item.successor_name}`);
  expect(shown).not.toHaveTextContent("You are handing over");
  expect(screen.queryByTestId(`provider-succession-cancel-${item.id}`)).toBeNull();
});

test("a non-404 failure shows a retry, then recovers", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  render(<ProviderSuccessionPanel />);
  expect(await screen.findByTestId("provider-succession-failed")).toHaveTextContent("couldn't be loaded");
  serve();
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("provider-succession")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-succession-failed")).toBeNull();
});

// Founder, 8 Nov 2026: the START form, offered while the server says so (can_start).
const lookup = routes.succession_provider_lookup;
const day = (days) => new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);

test("start a handover naming a provider found by email and confirmed by name", async () => {
  serve(routes.provider_succession_can_start);
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId("provider-succession-start-open"));
  fireEvent.change(screen.getByLabelText("Their EquineSync account email"), { target: { value: "vet@example.invalid" } });
  api.post.mockResolvedValueOnce({ data: lookup });
  fireEvent.click(screen.getByTestId("provider-succession-start-find-go"));
  expect(await screen.findByTestId("provider-succession-start-found")).toHaveTextContent(`Handing over to ${lookup.name}.`);
  expect(api.post).toHaveBeenLastCalledWith("/service-provider/succession/provider", { email: "vet@example.invalid" }, mockConfig);
  expect(screen.getByTestId("provider-succession-start-continue")).toBeDisabled();   // no date yet
  fireEvent.change(screen.getByTestId("provider-succession-start-day"), { target: { value: day(14) } });
  fireEvent.change(screen.getByTestId("provider-succession-start-note"), { target: { value: "  Retiring.  " } });
  fireEvent.click(screen.getByTestId("provider-succession-start-continue"));
  const ask = screen.getByTestId("provider-succession-start-confirm");
  expect(ask).toHaveTextContent(`The owner of each horse you hold is asked to accept ${lookup.name}. Nothing passes to them until an owner accepts.`);
  expect(ask).toHaveTextContent("Access through a practice isn't changed.");
  api.post.mockResolvedValueOnce({ data: {} });
  serve(routes.provider_succession_unnamed);
  fireEvent.click(screen.getByTestId("provider-succession-start-yes"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Handover started."));
  expect(api.post).toHaveBeenLastCalledWith("/service-provider/succession",
    { successor_user_id: lookup.user_id, handover_on: day(14), note: "Retiring." }, mockConfig);
});

test("start a handover naming nobody: each owner names one", async () => {
  serve(routes.provider_succession_can_start);
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId("provider-succession-start-open"));
  fireEvent.click(screen.getByTestId("provider-succession-start-none"));
  fireEvent.change(screen.getByTestId("provider-succession-start-day"), { target: { value: day(7) } });
  fireEvent.click(screen.getByTestId("provider-succession-start-continue"));
  expect(screen.getByTestId("provider-succession-start-confirm")).toHaveTextContent("The owner of each horse you hold is told you're leaving and can name a new provider, now or later.");
  api.post.mockResolvedValueOnce({ data: {} });
  fireEvent.click(screen.getByTestId("provider-succession-start-yes"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/service-provider/succession",
    { successor_user_id: null, handover_on: day(7), note: null }, mockConfig));
});

test("a refused start says why and keeps the form", async () => {
  serve(routes.provider_succession_can_start);
  render(<ProviderSuccessionPanel />);
  fireEvent.click(await screen.findByTestId("provider-succession-start-open"));
  fireEvent.click(screen.getByTestId("provider-succession-start-none"));
  fireEvent.change(screen.getByTestId("provider-succession-start-day"), { target: { value: day(7) } });
  fireEvent.click(screen.getByTestId("provider-succession-start-continue"));
  api.post.mockRejectedValueOnce(refused(422, "handover_on is a date (YYYY-MM-DD) from today to a year away."));
  fireEvent.click(screen.getByTestId("provider-succession-start-yes"));
  expect(await screen.findByTestId("provider-succession-start-notice")).toHaveTextContent("handover_on is a date");
  expect(toast.success).not.toHaveBeenCalled();
});

test("a handover naming nobody says so, and each horse waits for its owner to name someone", async () => {
  serve(routes.provider_succession_unnamed);
  render(<ProviderSuccessionPanel />);
  const one = routes.provider_succession_unnamed.items[0];
  const card = await screen.findByTestId(`provider-succession-${one.id}`);
  expect(card).toHaveTextContent("You're leaving. Each owner can name a new provider.");
  expect(screen.getByTestId(`provider-succession-request-${one.requests[0].id}`)).toHaveTextContent("Waiting for the owner to name someone");
  expect(screen.queryByTestId("provider-succession-start-open")).toBeNull();     // one is open: no second start
});
