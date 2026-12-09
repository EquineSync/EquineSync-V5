// FF-46-R009 part C: the /service-provider/horses page (where a handover's acceptance notice lands the successor), against
// what the real routes return to the successor (__fixtures__/provider_visit_routes.json).
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderHorses from "./ProviderHorses";
import routes from "./__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
let mockCurrent = true;
const mockContext = { capture: () => () => mockCurrent, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "pvs-free", role: "farrier" } }) }));
// Providers 5b: the ledger access card makes its own reads (HorseLedgerAccessPanel.ask.test.jsx); here it is only placed.
jest.mock("../components/HorseLedgerAccessPanel", () => ({
  MyLedgerAccessCard: ({ askForTime }) => <div data-testid="my-ledger-access-card-stub" data-ask={String(askForTime)} />,
}));

const CENTER = "/service-provider/operating-center";
const RECEIVED = "/service-provider/succession/received";
const HANDED = routes.received.horses[0];
const OTHER = routes.successor_center.shared_horses.find((horse) => horse.id !== HANDED.id);
const refused = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status } });
const serve = (over = {}) => api.get.mockImplementation((url) => {
  const body = { [CENTER]: routes.successor_center, [RECEIVED]: routes.received, ...over };
  if (url.includes("/predecessor-records")) return url.includes(HANDED.id) ? Promise.resolve({ data: routes.predecessor_records }) : Promise.reject(new Error(`unexpected ${url}`));
  const answer = body[url];
  if (answer instanceof Error) return Promise.reject(answer);
  return answer ? Promise.resolve({ data: answer }) : Promise.reject(new Error(`unexpected ${url}`));
});
const show = () => render(<MemoryRouter><ProviderHorses /></MemoryRouter>);
const recordsReads = () => api.get.mock.calls.filter(([url]) => url.includes("/predecessor-records"));
// This page's own reads; the roster section (FF-26-R001) makes its own, tested in ProviderLocationRoster.test.jsx.
const pageReads = () => api.get.mock.calls.filter(([url]) => url !== "/service-provider/roster");
const open = async (id) => fireEvent.click(await screen.findByTestId(`provider-horse-records-${id}`));

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; mockContext.locked = false; });

test("names every shared horse, and offers earlier records only on the one handed over", async () => {
  serve();
  show();
  expect(await screen.findByTestId(`provider-horse-${HANDED.id}`)).toHaveTextContent(HANDED.name);
  expect(screen.getByTestId(`provider-horse-${OTHER.id}`)).toHaveTextContent(OTHER.name);
  await open(HANDED.id);
  expect(await screen.findByTestId(`provider-predecessor-records-${HANDED.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId(`provider-horse-records-${OTHER.id}`)).toBeNull();
});

test("reads no records until a horse is opened, however many were handed over", async () => {
  const many = Array.from({ length: 200 }, (_, n) => ({ id: `pvs-many-${n}`, name: `Horse ${n}` }));
  serve({ [CENTER]: { ...routes.successor_center, shared_horses: many }, [RECEIVED]: { horses: many } });
  show();
  await screen.findByTestId("provider-horse-records-pvs-many-199");
  expect(recordsReads()).toHaveLength(0);
  api.get.mockClear();
  fireEvent.click(screen.getByTestId("provider-horse-records-pvs-many-3"));
  await waitFor(() => expect(recordsReads()).toHaveLength(1));
  expect(recordsReads()[0][0]).toContain("pvs-many-3");
});

test("opened records can be hidden again", async () => {
  serve();
  show();
  await open(HANDED.id);
  await screen.findByTestId(`provider-predecessor-records-${HANDED.id}`);
  fireEvent.click(screen.getByText("Hide earlier records"));
  expect(screen.queryByTestId(`provider-predecessor-records-${HANDED.id}`)).toBeNull();
});

test("a horse handed over beyond the roster's limit still shows", async () => {
  serve({ [CENTER]: { ...routes.successor_center, shared_horses: [] } });
  show();
  expect(await screen.findByTestId(`provider-horse-${HANDED.id}`)).toHaveTextContent(HANDED.name);
  expect(screen.queryByTestId("provider-horses-empty")).toBeNull();
});

test("a failed list of handovers keeps the horses, says so, and can be tried again", async () => {
  serve({ [RECEIVED]: refused(500) });
  show();
  expect(await screen.findByTestId("provider-horses-records-failed")).toHaveTextContent("could not be loaded");
  expect(screen.getByTestId(`provider-horse-${OTHER.id}`)).toHaveTextContent(OTHER.name);
  serve();
  fireEvent.click(screen.getByText("Try again"));
  await open(HANDED.id);
  expect(await screen.findByTestId(`provider-predecessor-records-${HANDED.id}`)).toBeInTheDocument();
  expect(screen.queryByTestId("provider-horses-records-failed")).toBeNull();
});

test("a failed read of one horse's records says so beside that horse, and the rest stands", async () => {
  api.get.mockImplementation((url) => {
    if (url === CENTER) return Promise.resolve({ data: routes.successor_center });
    if (url === RECEIVED) return Promise.resolve({ data: routes.received });
    return Promise.reject(refused(500));
  });
  show();
  await open(HANDED.id);
  expect(await screen.findByTestId(`provider-predecessor-failed-${HANDED.id}`)).toBeInTheDocument();
  expect(screen.getByTestId(`provider-horse-${OTHER.id}`)).toHaveTextContent(OTHER.name);
});

test("with the switch off it lists horses, says nothing of handovers, and doesn't ask", async () => {
  serve({ [CENTER]: { ...routes.successor_center, handovers_enabled: false } });
  show();
  expect(await screen.findByTestId(`provider-horse-${OTHER.id}`)).toBeInTheDocument();
  expect(screen.getByTestId("provider-horses")).not.toHaveTextContent("handover");
  expect(pageReads()).toHaveLength(1);
});

test("the switch going off between reads shows no failure", async () => {
  serve({ [RECEIVED]: refused(404) });
  show();
  await screen.findByTestId(`provider-horse-${OTHER.id}`);
  await waitFor(() => expect(pageReads()).toHaveLength(2));
  expect(screen.queryByTestId("provider-horses-records-failed")).toBeNull();
});

test("a locked session says to sign in, not that it's loading", async () => {
  mockContext.locked = true;
  serve();
  show();
  expect(await screen.findByTestId("provider-horses-locked")).toHaveTextContent("Sign in again");
});

test("an empty roster says nothing is shared yet", async () => {
  serve({ [CENTER]: { ...routes.successor_center, shared_horses: [] }, [RECEIVED]: { horses: [] } });
  show();
  expect(await screen.findByTestId("provider-horses-empty")).toHaveTextContent("No horses are shared with you yet");
});

test("a failed center read shows an error with a retry", async () => {
  serve({ [CENTER]: new Error("boom") });
  show();
  expect(await screen.findByText("Shared horses unavailable")).toBeInTheDocument();
  serve();
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId(`provider-horse-${HANDED.id}`)).toBeInTheDocument();
});

test("the provider's ledger access card is on the page, asking for more time offered", async () => {
  serve();
  show();
  await screen.findByTestId(`provider-horse-${OTHER.id}`);
  expect(screen.getByTestId("my-ledger-access-card-stub")).toHaveAttribute("data-ask", "true");
});

test("the complete roster by location shows on this page where the server has it, and nothing where it does not", async () => {
  const roster = { complete: true, horse_count: 1, location_count: 1,
    locations: [{ barn_id: "b1", barn_name: "Hillside Barn", horse_count: 1, horses: [{ id: OTHER.id, name: OTHER.name, services: [] }] }] };
  serve({ "/service-provider/roster": roster });
  const first = show();
  expect(await screen.findByTestId("provider-roster")).toHaveTextContent("Hillside Barn");
  first.unmount();
  serve({ "/service-provider/roster": refused(404) });
  show();
  await screen.findByTestId(`provider-horse-${OTHER.id}`);
  expect(screen.queryByTestId("provider-roster")).toBeNull();
});
