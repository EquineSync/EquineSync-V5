// FF-17-R009: the event pages and their menu entry open for a rider's guardian whatever their login, and for no other
// login their role doesn't open them to. The server says which riders the signed-in person decides events for.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useAuth } from "./context/AuthContext";
import { api } from "./lib/api";
import App from "./App";
import { resetTrainingEventsAvailable } from "./lib/trainingEventsCapability";
import { sealRecovery } from "./lib/recoveryLifecycle";

jest.mock("./context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("./lib/api", () => ({ ...jest.requireActual("./lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
jest.mock("./components/NotificationsBell", () => () => null);
jest.mock("./components/ProfileMenu", () => () => null);
jest.mock("./components/LaunchMoment", () => () => null);
const mockShownTo = [];  // every render of the events list, by the person signed in
jest.mock("./pages/TrainingEvents", () => ({ ...jest.requireActual("./pages/TrainingEvents"),
  TrainingEventsList: function MockTrainingEventsList() {
    mockShownTo.push(require("./context/AuthContext").useAuth().user.id);
    return <p data-testid="event-page">list</p>;
  }, TrainingEventDetail: () => <p data-testid="event-page">detail</p> }));
jest.mock("./pages/TrainingEventTravel", () => ({ section }) => <p data-testid="event-page">{section}</p>);
jest.mock("./pages/TrainingEventDutiesResults", () => ({ section }) => <p data-testid="event-page">{section}</p>);

const CAPABILITIES = "/training-events/capabilities";
const TIA = { id: "r-tia", full_name: "Tia" };
const OTHER_LOGINS = ["barn_owner", "veterinarian", "farrier", "service_provider", "groom", "working_student"];
const PAGES = [["", "list"], ["/e1", "detail"], ["/e1/duties", "duties"], ["/e1/results", "results"],
  ["/e1/transport", "transport"], ["/e1/costs", "costs"], ["/e1/itinerary", "itinerary"]];

const signIn = (role, id = `synthetic-${role}`) => useAuth.mockReturnValue({ loading: false,
  user: { id, role, full_name: "Synthetic person", barn_id: "barn-a", minor_status: "adult" } });
const answer = (capabilities) => api.get.mockReset().mockImplementation((path) => (path === CAPABILITIES
  ? Promise.resolve({ data: capabilities }) : Promise.reject(new Error("offline"))));
const open = (path) => { window.history.pushState({}, "", path); return render(<App />); };
const asked = () => api.get.mock.calls.filter(([path]) => path === CAPABILITIES).length;
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const menuLinks = () => {
  document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]').forEach((button) => fireEvent.click(button));
  return within(screen.getAllByTestId("sidebar")[0]).queryAllByRole("link", { name: "Training Events" });
};

beforeEach(() => { mockShownTo.length = 0; resetTrainingEventsAvailable(); sessionStorage.clear(); localStorage.clear(); });

test.each(OTHER_LOGINS)("a %s who acts for a rider has the menu entry once and opens the events", async (role) => {
  signIn(role);
  answer({ available: true, results: true, acts_for: [TIA] });
  open("/training-events");
  expect(await screen.findByTestId("event-page")).toHaveTextContent("list");
  await waitFor(() => expect(menuLinks()).toHaveLength(1));
  expect(menuLinks()[0]).toHaveAttribute("href", "/training-events");
  expect(asked()).toBe(1);  // the menu and the page share one answer
});

test.each(OTHER_LOGINS)("a %s who acts for no rider has no menu entry and is refused the page", async (role) => {
  signIn(role);
  answer({ available: true, results: true, acts_for: [] });
  open("/training-events");
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  await settle();
  expect(screen.queryByTestId("event-page")).toBeNull();
  expect(menuLinks()).toHaveLength(0);
});

test.each(PAGES)("a guardian's login opens %s, and the same login without a rider does not", async (page, shown) => {
  signIn("barn_owner");
  answer({ available: true, results: true, acts_for: [TIA] });
  const { unmount } = open(`/training-events${page}`);
  expect(await screen.findByTestId("event-page")).toHaveTextContent(shown);
  unmount();
  resetTrainingEventsAvailable();
  answer({ available: true, results: true, acts_for: [] });
  open(`/training-events${page}`);
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  expect(screen.queryByTestId("event-page")).toBeNull();
});

test("nothing is refused or shown until the server has answered", async () => {
  signIn("barn_owner");
  let reply;
  api.get.mockReset().mockImplementation((path) => (path === CAPABILITIES
    ? new Promise((resolve) => { reply = resolve; }) : Promise.reject(new Error("offline"))));
  open("/training-events");
  await waitFor(() => expect(reply).toBeDefined());
  expect(screen.queryByTestId("forbidden-page")).toBeNull();
  expect(screen.queryByTestId("event-page")).toBeNull();
  await act(async () => reply({ data: { available: true, acts_for: [TIA] } }));
  expect(screen.getByTestId("event-page")).toBeInTheDocument();
});

test("a failed read is no refusal: the page says so, and asking again opens it", async () => {
  signIn("barn_owner");
  api.get.mockReset().mockRejectedValue(new Error("offline"));
  open("/training-events");
  const retry = await screen.findByRole("button", { name: "Try Again" });
  expect(screen.getByText(/Events could not be loaded/)).toHaveAttribute("role", "alert");
  expect(screen.queryByTestId("forbidden-page")).toBeNull();
  expect(screen.queryByTestId("event-page")).toBeNull();
  answer({ available: true, acts_for: [TIA] });
  fireEvent.click(retry);
  expect(await screen.findByTestId("event-page")).toBeInTheDocument();
});

test("while one person's answer is on screen, the next person signed in is asked about first", async () => {
  signIn("barn_owner", "keeper-1");
  answer({ available: true, acts_for: [TIA] });
  const { rerender } = open("/training-events");
  expect(await screen.findByTestId("event-page")).toBeInTheDocument();
  signIn("barn_owner", "keeper-2");
  answer({ available: true, acts_for: [] });
  rerender(<App />);
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  expect([...new Set(mockShownTo)]).toEqual(["keeper-1"]);  // not for a single render of the next person's
});

test.each([[{ available: false, acts_for: [TIA] }, "events off"], [{ available: true }, "a server that names no riders"],
  [{ available: true, acts_for: true }, "an answer that isn't a list"]])("%j opens nothing for another login: %s", async (capabilities) => {
  signIn("veterinarian");
  answer(capabilities);
  open("/training-events");
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  expect(menuLinks()).toHaveLength(0);
});

test.each(["parent", "horse_owner", "rider", "trainer", "barn_manager", "admin"])(
  "a %s has the events as before, acting for a rider or not", async (role) => {
    signIn(role);
    answer({ available: true, results: true });
    open("/training-events");
    expect(await screen.findByTestId("event-page")).toHaveTextContent("list");
    await waitFor(() => expect(menuLinks()).toHaveLength(1));
  });

test("one person's riders never open the events for the next person to sign in", async () => {
  signIn("barn_owner", "keeper-1");
  answer({ available: true, acts_for: [TIA] });
  const { unmount } = open("/training-events");
  expect(await screen.findByTestId("event-page")).toBeInTheDocument();
  unmount();
  signIn("barn_owner", "keeper-2");
  answer({ available: true, acts_for: [] });
  open("/training-events");
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
  expect(menuLinks()).toHaveLength(0);
});

test("the answer is forgotten at sign-out, so the same person is asked about again", async () => {
  signIn("barn_owner");
  answer({ available: true, acts_for: [TIA] });
  const { unmount } = open("/training-events");
  expect(await screen.findByTestId("event-page")).toBeInTheDocument();
  unmount();
  await act(async () => { await sealRecovery(); });
  answer({ available: true, acts_for: [] });
  open("/training-events");
  expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
});
