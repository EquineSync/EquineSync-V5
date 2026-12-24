// FF-01-R006: a page that throws while rendering says so inside the shell. The menu and the header stay, another page
// opens as usual, and the error is reported but never shown. Drawn in the real shell, with synthetic pages.
import React, { useEffect, useState } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate, useSearchParams } from "react-router-dom";
import AppShell from "./AppShell";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn-a", set: jest.fn() },
  sessionIdentity: { get: () => ({ userId: "owner", barnId: "barn-a" }), version: () => 1, credentialsCurrent: () => true },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const WORDS = "This page could not be shown. Try again, or open another page from the menu.";
let mounts, width, caught, mockAnswer, logged;

// A page as many are: it keeps the error it was sent and draws it. An error sent as an object cannot be drawn.
function Payment() {
  const [error, setError] = useState(null);
  useEffect(() => { mounts += 1; }, []);
  return <div data-testid="payment-page"><button onClick={() => setError(mockAnswer)}>Pay</button><p>{error}</p></div>;
}
function Filtered() {
  const [params, setParams] = useSearchParams();
  return <div><input aria-label="Note" /><button onClick={() => setParams({ view: "week" })}>Week</button><output data-testid="view">{params.get("view") || "day"}</output></div>;
}
function Back() {
  const navigate = useNavigate();
  return <><button onClick={() => navigate(-1)}>Browser back</button>
    <button onClick={() => navigate("/horses?from=redirect", { replace: true })}>Redirect here</button></>;
}

const show = (path = "/horses") => render(
  <MemoryRouter initialEntries={[path]}>
    <Back />
    <Routes><Route element={<AppShell />}>
      <Route path="/horses" element={<Payment />} />
      <Route path="/my-bills" element={<h1>Billing page</h1>} />
      <Route path="/filtered" element={<Filtered />} />
    </Route></Routes>
  </MemoryRouter>, { onCaughtError: (error) => caught.push(error) });
// The menu folds the sections the current page is not in, so each is opened before a link is looked for.
const menuLink = (name) => {
  const menu = within(screen.getByTestId("sidebar"));
  menu.getAllByRole("button", { expanded: false }).filter((button) => /-header$/.test(button.dataset.testid || "")).forEach((button) => fireEvent.click(button));
  return menu.getByRole("link", { name, exact: true });
};
const breakPage = () => fireEvent.click(screen.getByRole("button", { name: "Pay" }));

beforeEach(() => {
  jest.clearAllMocks();
  mounts = 0; width = 1440; caught = [];
  mockAnswer = { code: "synthetic-code", message: "Synthetic server words" };
  window.matchMedia = jest.fn((query) => ({ media: query, matches: query.startsWith("(min-width") ? width >= 1024 : width <= 1023,
    addEventListener: jest.fn(), removeEventListener: jest.fn(), addListener: jest.fn(), removeListener: jest.fn() }));
  useAuth.mockReturnValue({ loading: false, logout: jest.fn(), user: { id: "owner", full_name: "Synthetic Owner",
    role: "horse_owner", barn_id: "barn-a", barn_name: "Synthetic barn", onboarding_completed: true } });
  api.get.mockResolvedValue({ data: [] });
  logged = jest.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => { logged.mockRestore(); });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

test("a page that cannot draw an answer says so, and the menu and header stay", async () => {
  show(); await settle();
  breakPage();
  expect(screen.getByRole("alert")).toHaveTextContent(WORDS);
  expect(screen.queryByTestId("payment-page")).not.toBeInTheDocument();
  expect(within(screen.getByRole("main")).getByTestId("page-problem")).toBeVisible();
  expect(menuLink("Billing")).toHaveAttribute("href", "/my-bills");
  expect(screen.getByRole("button", { name: "Notifications" })).toBeInTheDocument();
});

test("the error is reported, and none of it is shown", async () => {
  show(); await settle();
  breakPage();
  expect(caught).toHaveLength(1);
  expect(caught[0]).toBeInstanceOf(Error);
  expect(logged).toHaveBeenCalledWith("The page could not be shown", caught[0]);
  expect(screen.getByTestId("page-problem").textContent).toBe(`${WORDS}Try again`);
});

test("another page opens from the menu, and going back draws the first page afresh", async () => {
  show(); await settle();
  breakPage();
  fireEvent.click(menuLink("Billing"));
  expect(await screen.findByRole("heading", { name: "Billing page" })).toBeInTheDocument();
  expect(screen.queryByTestId("page-problem")).not.toBeInTheDocument();
  expect(mounts).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
  expect(await screen.findByTestId("payment-page")).toBeInTheDocument();
  expect(mounts).toBe(2);
});

test("a redirect to the same page clears the notice and draws the page afresh", async () => {
  show(); await settle();
  breakPage();
  fireEvent.click(screen.getByRole("button", { name: "Redirect here" }));
  expect(await screen.findByTestId("payment-page")).toBeInTheDocument();
  expect(screen.queryByTestId("page-problem")).not.toBeInTheDocument();
  expect(mounts).toBe(2);
});

test("Try again mounts the page afresh, and it can fail and be tried again", async () => {
  show(); await settle();
  breakPage();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByTestId("payment-page")).toBeInTheDocument();
  expect(mounts).toBe(2);
  breakPage();
  expect(screen.getByTestId("page-problem")).toBeInTheDocument();
  mockAnswer = "Your card was declined.";
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  breakPage();
  expect(screen.getByText("Your card was declined.")).toBeInTheDocument();
  expect(screen.queryByTestId("page-problem")).not.toBeInTheDocument();
});

test("a page that did not fail keeps what was typed when its address changes", async () => {
  show("/filtered"); await settle();
  fireEvent.change(screen.getByLabelText("Note"), { target: { value: "half written" } });
  fireEvent.click(screen.getByRole("button", { name: "Week" }));
  await waitFor(() => expect(screen.getByTestId("view")).toHaveTextContent("week"));
  expect(screen.getByLabelText("Note")).toHaveValue("half written");
});

test("on a phone the bottom menu stays and leads away from the page", async () => {
  width = 390;
  show(); await settle();
  breakPage();
  const bottom = screen.getByRole("navigation", { name: "Mobile navigation" });
  expect(within(bottom).getByRole("button", { name: "More" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open menu" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Open menu" }));
  await screen.findByRole("dialog", { name: "Navigation" });
  fireEvent.click(menuLink("Billing"));
  expect(await screen.findByText("Billing page")).toBeInTheDocument();
  expect(screen.queryByTestId("page-problem")).not.toBeInTheDocument();
});
