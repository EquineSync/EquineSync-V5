import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { BrowserRouter, Link, Route, Routes, useNavigate } from "react-router-dom";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { api, sessionIdentity, tokens } from "./api";
import { NavigationOriginTracker, originIdentity, resetNavigationOrigins } from "./navigationOrigin";
import BackLink from "../components/BackLink";

// The real session provider re-reads the session on every browser back and
// forward (no user for a moment); the app-wide Back must survive that.
jest.mock("./writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("./analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const owner = { id: "a", full_name: "Bailey", role: "barn_owner", barn_id: "barn-a" };
function Tracker() { const { user, loading } = useAuth(); return <NavigationOriginTracker identity={originIdentity({ user, loading })} />; }
function Gate({ children }) { const { user, loading } = useAuth(); if (loading) return <p>Confirming</p>; return user ? children : <p>Sign in</p>; }
function BrowserBack() { const navigate = useNavigate(); return <button onClick={() => navigate(-1)}>browser back</button>; }

beforeEach(() => {
  resetNavigationOrigins();
  localStorage.clear();
  tokens.clear();
  sessionIdentity.set(null);
  tokens.set({ token: "access-a", refresh_token: "refresh-a" });
  jest.spyOn(api, "get").mockResolvedValue({ data: owner });
  window.history.replaceState(null, "", "/owner-portal");
});
afterEach(() => jest.restoreAllMocks());

const app = (
  <BrowserRouter><AuthProvider><Tracker /><BrowserBack /><Gate><Routes>
    <Route path="/owner-portal" element={<div><BackLink /><Link to="/arena-schedule">to arena</Link></div>} />
    <Route path="/arena-schedule" element={<div><BackLink /><Link to="/horses/h1">to horse</Link></div>} />
    <Route path="/horses/:id" element={<div><BackLink />Horse page</div>} />
  </Routes></Gate></AuthProvider></BrowserRouter>
);

test("after the browser's back, a page still offers Back to where it was opened from", async () => {
  render(app);
  fireEvent.click(await screen.findByText("to arena"));
  fireEvent.click(screen.getByText("to horse"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/arena-schedule");
  const sessionReads = () => api.get.mock.calls.filter(([url]) => url === "/auth/me").length;
  const before = sessionReads();
  await act(async () => { fireEvent.click(screen.getByText("browser back")); });
  await screen.findByText("to horse");
  expect(sessionReads()).toBeGreaterThan(before);   // the re-read this test exists for really happened
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
});

test("app Back returns to the opening page without offering a way back to the page left", async () => {
  render(app);
  fireEvent.click(await screen.findByText("to arena"));
  await act(async () => { fireEvent.click(screen.getByTestId("app-back")); });
  await screen.findByText("to arena");
  expect(window.location.pathname).toBe("/owner-portal");
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
