// FF-07-R009: the Transfers page has a way home and back, keeps them when a read fails, and narrows to one horse
// when the horse's page links here.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr-1", role: "barn_manager", barn_id: "b1" } }) }));
import { api } from "../lib/api";
import HorseTransfers from "./HorseTransfers";

const mount = (path = "/horse-transfers") => render(<MemoryRouter initialEntries={[path]}><HorseTransfers /></MemoryRouter>);

afterEach(() => { jest.clearAllMocks(); });

test("a failed read keeps the heading, a link to the feature's home and the reason", async () => {
  api.get.mockImplementation((url) => url === "/horse-transfers/pending"
    ? Promise.reject({ response: { status: 500, data: { detail: "Transfers could not be read." } } })
    : Promise.resolve({ data: {} }));
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("Transfers could not be read.");
  expect(screen.getByRole("heading", { name: "Pending Transfers" })).toBeInTheDocument();
  expect(screen.getByTestId("feature-home-title")).toHaveAttribute("href", "/horse-transfers");
});

test("opened for one horse, it asks for that horse's transfers and says so, with a way to see them all", async () => {
  api.get.mockImplementation((url) => url === "/horse-transfers/pending"
    ? Promise.resolve({ data: { items: [{ id: "t1", horse_id: "h1", horse_name: "Bella", status: "pending_acceptance" }] } })
    : Promise.resolve({ data: {} }));
  mount("/horse-transfers?horse_id=h1");
  expect(await screen.findByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only. Show every transfer");
  expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", { params: { horse_id: "h1" } });
  // "Show every transfer" stays in the app and asks again, unfiltered.
  fireEvent.click(screen.getByText("Show every transfer"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", undefined));
  expect(screen.queryByTestId("horse-transfers-filter")).toBeNull();
});

test("opened from the menu, it asks for every transfer", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", undefined));
  expect(screen.queryByTestId("horse-transfers-filter")).toBeNull();
});

test("a refused read shows the safe unavailable state with a way home, and nothing of the transfers", async () => {
  api.get.mockImplementation((url) => url === "/horse-transfers/pending"
    ? Promise.reject({ response: { status: 403, data: { detail: "Only the owner side sees this horse's transfers." } } })
    : Promise.resolve({ data: {} }));
  mount("/horse-transfers?horse_id=h1");
  expect(await screen.findByTestId("horse-transfers-unavailable")).toBeInTheDocument();
  expect(screen.getByTestId("unavailable-home")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Pending Transfers" })).toBeInTheDocument();
  expect(screen.queryByTestId("horse-transfers-error")).toBeNull();
});

test("a failed read whose reason isn't text says the transfers couldn't be loaded, and can be tried again", async () => {
  let calls = 0;
  api.get.mockImplementation((url) => {
    if (url !== "/horse-transfers/pending") return Promise.resolve({ data: {} });
    calls += 1;
    return calls === 1 ? Promise.reject({ response: { status: 503, data: { detail: { code: "busy" } } } })
      : Promise.resolve({ data: { items: [] } });
  });
  mount();
  expect(await screen.findByRole("alert")).toHaveTextContent("Transfers couldn't be loaded.");
  fireEvent.click(screen.getByTestId("horse-transfers-retry"));
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
});

test("after the filter moves to another horse and that read fails, the last horse's name isn't shown", async () => {
  api.get.mockImplementation((url, config) => {
    if (url !== "/horse-transfers/pending") return Promise.resolve({ data: {} });
    return config?.params?.horse_id === "h1"
      ? Promise.resolve({ data: { items: [{ id: "t1", horse_id: "h1", horse_name: "Bella", status: "pending_acceptance" }] } })
      : Promise.reject({ response: { status: 503 } });
  });
  render(<MemoryRouter initialEntries={["/horse-transfers?horse_id=h1"]}>
    <HorseTransfers /><Link to="/horse-transfers?horse_id=h2">Another horse</Link>
  </MemoryRouter>);
  expect(await screen.findByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only.");
  fireEvent.click(screen.getByText("Another horse"));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For one horse only.");
  expect(screen.getByTestId("horse-transfers-filter")).not.toHaveTextContent("Bella");
});

function Where() { const { pathname, search } = useLocation(); return <output data-testid="where">{pathname}{search}</output>; }

test("FF-07-AC009: from the horse's page into its transfers, the title goes home and Back returns to the horse", async () => {
  resetNavigationOrigins();
  api.get.mockResolvedValue({ data: { items: [] } });
  render(<MemoryRouter initialEntries={["/horses/h1"]}>
    <NavigationOriginTracker identity="mgr-1:barn_manager" />
    <Routes>
      <Route path="/horses/:id" element={<Link to="/horse-transfers?horse_id=h1">Transfers for this horse</Link>} />
      <Route path="/horse-transfers" element={<HorseTransfers />} />
    </Routes>
    <Where />
  </MemoryRouter>);
  fireEvent.click(screen.getByText("Transfers for this horse"));
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  expect(screen.getByTestId("feature-home-title")).toHaveAttribute("href", "/horse-transfers");
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/horses/h1");
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/horses/h1");
});

// G-181: opened for one horse, the line names the horse from the horse's own read, so it names it with nothing
// pending. The order: the horse read's name, then the first transfer's, then "one horse".
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const transfer = (horseName) => ({ id: "t1", horse_id: "h1", horse_name: horseName, status: "pending_acceptance" });
const twoHorses = () => render(<MemoryRouter initialEntries={["/horse-transfers?horse_id=h1"]}>
  <HorseTransfers /><Link to="/horse-transfers?horse_id=h2">Another horse</Link>
</MemoryRouter>);

test("G-181: with nothing pending, it names the horse from the horse's own read", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1") return Promise.resolve({ data: { id: "h1", name: "Bella" } });
    return Promise.resolve({ data: { items: [] } });
  });
  mount("/horse-transfers?horse_id=h1");
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only. Show every transfer"));
  expect(api.get).toHaveBeenCalledWith("/horses/h1");
});

test("G-181: the horse's own name comes before the name on its first transfer", async () => {
  api.get.mockImplementation((url) => url === "/horses/h1"
    ? Promise.resolve({ data: { id: "h1", name: "Bella" } })
    : Promise.resolve({ data: { items: [transfer("Bella's old name")] } }));
  mount("/horse-transfers?horse_id=h1");
  await waitFor(() => expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only."));
  expect(screen.getByTestId("horse-transfers-filter")).not.toHaveTextContent("old name");
});

test.each([
  ["a pending transfer", [transfer("Comet")], "For Comet only."],
  ["nothing pending", [], "For one horse only."],
])("G-181: a refused horse read shows no error and falls back, with %s", async (_, items, words) => {
  api.get.mockImplementation((url) => url === "/horses/h1"
    ? Promise.reject({ response: { status: 404, data: { detail: "Horse not found" } } })
    : Promise.resolve({ data: { items } }));
  mount("/horse-transfers?horse_id=h1");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h1"));
  expect(await screen.findByTestId("horse-transfers-filter")).toHaveTextContent(words);
  await act(async () => {});   // let the refused read settle
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent(words);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/Horse not found/)).toBeNull();
});

test("G-181: a horse read for an earlier horse is dropped when it comes back late", async () => {
  const late = deferred();
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1") return late.promise;
    if (url === "/horses/h2") return Promise.resolve({ data: { id: "h2", name: "Comet" } });
    return Promise.resolve({ data: { items: [] } });
  });
  twoHorses();
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Another horse"));
  await waitFor(() => expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Comet only."));
  await act(async () => { late.resolve({ data: { id: "h1", name: "Bella" } }); });
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Comet only.");
  expect(screen.getByTestId("horse-transfers-filter")).not.toHaveTextContent("Bella");
});

test("G-181: moved to another horse whose name hasn't come back, the last horse's name isn't shown", async () => {
  const slow = deferred();
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1") return Promise.resolve({ data: { id: "h1", name: "Bella" } });
    if (url === "/horses/h2") return slow.promise;
    return Promise.resolve({ data: { items: [] } });
  });
  twoHorses();
  await waitFor(() => expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only."));
  fireEvent.click(screen.getByText("Another horse"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horse-transfers/pending", { params: { horse_id: "h2" } }));
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For one horse only.");
  expect(screen.getByTestId("horse-transfers-filter")).not.toHaveTextContent("Bella");
  await act(async () => { slow.resolve({ data: { id: "h2", name: "Comet" } }); });
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Comet only.");
});

test("G-181: opened from the menu, it asks for no horse", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  mount();
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  expect(api.get.mock.calls.some(([url]) => url.startsWith("/horses/"))).toBe(false);
});

test("G-181: when the horse is read again and that read is refused, the name falls back", async () => {
  let horseReads = 0;
  let pendingReads = 0;
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1") {
      horseReads += 1;
      return horseReads === 1 ? Promise.resolve({ data: { id: "h1", name: "Bella" } })
        : Promise.reject({ response: { status: 404, data: { detail: "Horse not found" } } });
    }
    if (url !== "/horse-transfers/pending") return Promise.resolve({ data: {} });
    pendingReads += 1;
    return pendingReads === 1 ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: { items: [] } });
  });
  mount("/horse-transfers?horse_id=h1");
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For Bella only."));
  fireEvent.click(screen.getByTestId("horse-transfers-retry"));
  expect(await screen.findByTestId("horse-transfers-empty")).toBeInTheDocument();
  await waitFor(() => expect(horseReads).toBe(2));
  await act(async () => {});
  expect(screen.getByTestId("horse-transfers-filter")).toHaveTextContent("For one horse only.");
  expect(screen.queryByRole("alert")).toBeNull();
});
