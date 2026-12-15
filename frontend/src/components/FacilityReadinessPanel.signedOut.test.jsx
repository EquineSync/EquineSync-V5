// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// The read is GET /dashboard/readiness. A 403 and a 500 are in FacilityReadinessPanel.readiness.test.jsx ("a refused read
// says readiness isn't available, with no states and no Try again", "a failed read makes every area unknown with the
// time it was tried, and Try again reads again").
import React from "react";
import { act, render, screen, fireEvent } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../lib/api";
import FacilityReadinessPanel from "./FacilityReadinessPanel";

const AREAS = ["horses", "staff", "owners", "schedules", "billing", "documents", "emergency_contacts", "permissions"];
const settle = async () => { await act(async () => {}); };
const panel = () => screen.getByTestId("facility-readiness-panel");
const tile = (id) => screen.getByTestId(`readiness-${id}`);
const pillOf = (el) => el.querySelector("[data-tone]");
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
beforeEach(() => { jest.clearAllMocks(); });

test("a 401 clears every area the panel showed, with no 'Checked' time and no Try again, and says to sign in again", async () => {
  const retry = held();
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockReturnValueOnce(retry.promise);
  render(<FacilityReadinessPanel progress={{ completed: false, steps: { horses: "complete" } }} steps={[{ id: "horses" }]} />);
  await settle();
  // The failed read's line, its states and its times are there; Try again starts the read that is held open.
  expect(screen.getByTestId("facility-readiness-panel-failed")).toHaveTextContent("Readiness could not be checked.");
  expect(screen.getByTestId("readiness-billing-as-of")).toHaveTextContent(/Checked/);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await settle();
  // Just before the 401: every area is on the panel, saying it is checking.
  for (const id of AREAS) expect(tile(id)).toHaveTextContent("Checking…");
  expect(screen.queryByTestId("facility-readiness-panel-read-signed-out")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);

  await act(async () => { retry.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("facility-readiness-panel-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  // No areas at all, as on a refusal: an empty tile would read as an area with nothing to say.
  for (const id of AREAS) expect(screen.queryByTestId(`readiness-${id}`)).toBeNull();
  expect(panel()).not.toHaveTextContent("Checking…");
  expect(screen.queryByTestId("facility-readiness-panel-failed")).toBeNull();
  expect(screen.queryByTestId("facility-readiness-panel-refused")).toBeNull();
  expect(screen.queryByText(/could not be checked/i)).toBeNull();
  expect(screen.queryByText(/could not be read/i)).toBeNull();
  expect(panel().querySelector("[data-testid$='-as-of']")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(document.querySelector("[data-tone='success']")).toBeNull();
  // The panel's own heading and its setup pill stay, and no further read is started.
  expect(screen.getByRole("heading", { name: "Facility Readiness" })).toBeInTheDocument();
  expect(pillOf(panel())).toHaveTextContent("Setup in progress");
  expect(api.get).toHaveBeenCalledTimes(2);
});

// Unchanged.
test("a 404 is still said in the refusal's words with no areas, as a 403 is", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(screen.getByTestId("facility-readiness-panel-refused")).toHaveTextContent("Readiness isn't available to you.");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  for (const id of ["billing", "horses"]) expect(screen.queryByTestId(`readiness-${id}`)).toBeNull();
  expect(screen.queryByTestId("facility-readiness-panel-read-signed-out")).toBeNull();
});

test("no response still makes every area unknown with the time it was tried and Try again, never the sign-in line", async () => {
  api.get.mockRejectedValue(new Error("Network Error"));
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(screen.getByTestId("facility-readiness-panel-failed")).toHaveTextContent(
    "Readiness could not be checked. Nothing below is known to be ready.");
  expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  for (const id of ["billing", "documents", "permissions"]) {
    expect(pillOf(tile(id))).toHaveTextContent("Unknown");
    expect(screen.getByTestId(`readiness-${id}-as-of`)).toHaveTextContent(/Checked/);
  }
  expect(tile("horses")).toHaveTextContent("The count could not be read");
  expect(screen.queryByTestId("facility-readiness-panel-read-signed-out")).toBeNull();
});
