// FF-07-R009: the Transfers page has a way home and back, keeps them when a read fails, and narrows to one horse
// when the horse's page links here.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  expect(screen.getByRole("heading", { name: "Pending transfers" })).toBeInTheDocument();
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
  expect(screen.getByRole("heading", { name: "Pending transfers" })).toBeInTheDocument();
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
