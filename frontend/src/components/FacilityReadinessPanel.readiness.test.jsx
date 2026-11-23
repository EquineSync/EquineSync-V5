// FF-01-R003 (R003-2b): "Readiness cards state configured / awaiting review / unavailable, with an as-of time.
// Operational readiness is never inferred from setup completeness." AC003: an integration with unknown health "shows
// Unknown with its source as-of time and no green-ready claim". The lead (22 Nov 2026): every state pill has words, and
// green is on Configured only; counts are facts, never configured.
import React from "react";
import { act, render, screen, fireEvent, within } from "@testing-library/react";

const MANAGER = { id: "manager", role: "barn_manager", barn_id: "synthetic-barn" };
let mockUser = MANAGER;
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../lib/api";
import FacilityReadinessPanel from "./FacilityReadinessPanel";

const AS_OF = "2026-11-22T21:00:00+00:00";
const area = (state, words, source, as_of = AS_OF) => ({ state, words, source, as_of });
const payload = (over = {}) => ({
  as_of: AS_OF,
  areas: {
    billing: area("configured", "Payouts are set up", "stripe_connect", "2026-11-20T09:15:00+00:00"),
    documents: area("unavailable", "Test mode: signatures are not binding", "docusign"),
    permissions: area("unavailable", "Not tracked yet", "platform"),
    ...over,
  },
  counts: { horses: { count: 3, as_of: AS_OF }, owners: { count: 1, as_of: AS_OF }, staff: { count: 1, as_of: AS_OF },
    schedules: { count: 0, as_of: AS_OF }, emergency_contacts: { count: 2, as_of: AS_OF } },
});
const settle = async () => { await act(async () => {}); };
const tile = (id) => screen.getByTestId(`readiness-${id}`);
const pillOf = (el) => el.querySelector("[data-tone]");

beforeEach(() => { jest.clearAllMocks(); mockUser = MANAGER; });

test("each source area says its state in words, with its as-of time and source; green is on Configured only", async () => {
  api.get.mockResolvedValue({ data: payload() });
  render(<FacilityReadinessPanel progress={{ completed: false, steps: {} }} steps={[]} />);
  await settle();
  expect(api.get).toHaveBeenCalledWith("/dashboard/readiness", expect.anything());
  expect(pillOf(tile("billing"))).toHaveTextContent("Configured");
  expect(pillOf(tile("billing"))).toHaveAttribute("data-tone", "success");
  expect(tile("billing")).toHaveTextContent("Payouts are set up");
  expect(within(tile("billing")).getByTestId("readiness-billing-as-of")).toHaveTextContent("Stripe Connect");
  expect(within(tile("billing")).getByTestId("readiness-billing-as-of").querySelector("time")).toHaveAttribute("dateTime", "2026-11-20T09:15:00+00:00");
  expect(pillOf(tile("documents"))).toHaveTextContent("Unavailable");
  expect(tile("documents")).toHaveTextContent("Test mode: signatures are not binding");
  expect(pillOf(tile("permissions"))).toHaveTextContent("Unavailable");
  expect(tile("permissions")).toHaveTextContent("Not tracked yet");
  // Green appears only where something is configured.
  const green = [...document.querySelectorAll("[data-tone='success']")];
  expect(green).toHaveLength(1);
  expect(green[0]).toHaveTextContent("Configured");
});

test("AC003: a source read that is unknown says Unknown with its as-of time, never green", async () => {
  api.get.mockResolvedValue({ data: payload({ billing: area("unknown", "Payout status could not be read", "stripe_connect") }) });
  render(<FacilityReadinessPanel progress={{ completed: true }} steps={[]} />);
  await settle();
  const pill = pillOf(tile("billing"));
  expect(pill).toHaveTextContent("Unknown");
  expect(pill).not.toHaveAttribute("data-tone", "success");
  expect(tile("billing")).toHaveTextContent("Payout status could not be read");
  expect(within(tile("billing")).getByTestId("readiness-billing-as-of").querySelector("time")).toHaveAttribute("dateTime", AS_OF);
  expect(document.querySelector("[data-tone='success']")).toBeNull();
});

test("awaiting review is said in words and is not green", async () => {
  api.get.mockResolvedValue({ data: payload({ billing: area("awaiting_review", "Stripe is reviewing the payout details", "stripe_connect") }) });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(pillOf(tile("billing"))).toHaveTextContent("Awaiting review");
  expect(pillOf(tile("billing"))).not.toHaveAttribute("data-tone", "success");
});

test("counts are facts with an as-of time, never a readiness state", async () => {
  api.get.mockResolvedValue({ data: payload() });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(within(tile("horses")).getByTestId("readiness-horses-count")).toHaveTextContent("3 horses on record");
  expect(within(tile("owners")).getByTestId("readiness-owners-count")).toHaveTextContent("1 owner on record");
  expect(within(tile("staff")).getByTestId("readiness-staff-count")).toHaveTextContent("1 staff member on record");
  expect(within(tile("schedules")).getByTestId("readiness-schedules-count")).toHaveTextContent("0 schedules on record");
  expect(within(tile("emergency_contacts")).getByTestId("readiness-emergency_contacts-count")).toHaveTextContent("2 emergency contacts on record");
  for (const id of ["horses", "owners", "staff", "schedules", "emergency_contacts"]) {
    expect(pillOf(tile(id))).toBeNull();                       // no state pill on a count
    expect(tile(id)).not.toHaveTextContent(/Configured|Ready|Done/);
  }
});

test("a finished setup step is said in plain words, never as a green Done", async () => {
  api.get.mockResolvedValue({ data: payload() });
  render(<FacilityReadinessPanel progress={{ steps: { horses: "complete" } }} steps={[{ id: "horses" }]} />);
  await settle();
  // The checklist is each person's own (routes/onboarding._progress_key), so the line says whose it is.
  expect(within(tile("horses")).getByTestId("readiness-horses-setup")).toHaveTextContent("On your setup checklist: finished");
  expect(pillOf(tile("horses"))).toBeNull();
});

test("a count missing from the answer is unknown, never a blank tile", async () => {
  const body = payload();
  delete body.counts.staff;
  api.get.mockResolvedValue({ data: body });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(tile("staff")).toHaveTextContent("The count could not be read");
  expect(pillOf(tile("staff"))).toHaveTextContent("Unknown");
  expect(within(tile("staff")).getByTestId("readiness-staff-as-of").querySelector("time")).toHaveAttribute("dateTime", AS_OF);
});

test("a configured area with no as-of time is unknown, never green", async () => {
  const body = payload();
  delete body.areas.billing.as_of;
  api.get.mockResolvedValue({ data: body });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(pillOf(tile("billing"))).toHaveTextContent("Unknown");
  expect(document.querySelector("[data-tone='success']")).toBeNull();
});

test("a refused read says readiness isn't available, with no states and no Try again", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(screen.getByTestId("facility-readiness-panel-refused")).toHaveTextContent("Readiness isn't available to you.");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByText(/could not be checked/i)).toBeNull();
  expect(document.querySelector("[data-tone='success']")).toBeNull();
  // No tiles at all: an empty tile would read as an area with nothing to say.
  for (const id of ["billing", "horses"]) expect(screen.queryByTestId(`readiness-${id}`)).toBeNull();
});

test("a failure that arrives after the person or barn changed is dropped", async () => {
  let fail;
  api.get.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject; })).mockReturnValue(new Promise(() => {}));
  const { rerender } = render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  mockUser = { id: "manager-elsewhere", role: "barn_manager", barn_id: "another-barn" };
  rerender(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  await act(async () => { fail({ response: { status: 500 } }); });
  expect(screen.queryByText(/could not be checked/i)).toBeNull();
  expect(tile("billing")).toHaveTextContent("Checking…");
});

test("an answer that arrives after the person or barn changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; })).mockReturnValue(new Promise(() => {}));
  const { rerender } = render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  mockUser = { id: "manager-elsewhere", role: "barn_manager", barn_id: "another-barn" };
  rerender(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  await act(async () => { answer({ data: payload() }); });
  expect(screen.queryByText("Payouts are set up")).toBeNull();
  expect(document.querySelector("[data-tone='success']")).toBeNull();
});

test("a seal before a barn switch clears what was shown, though the person and barn have not changed yet", async () => {
  // Mac 2, R003-2b mutant F6: with the same person and barn the read effect does not re-run, so only the lock
  // callback clears the panel between the seal (BarnSwitcher calls sealRecovery) and the reload.
  const { sealRecovery } = require("../lib/recoveryLifecycle");
  api.get.mockResolvedValue({ data: payload() });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(pillOf(tile("billing"))).toHaveTextContent("Configured");
  await act(async () => { await sealRecovery(); });
  expect(screen.queryByText("Payouts are set up")).toBeNull();
  expect(tile("billing")).toHaveTextContent("Checking…");
});

test("a change of person or barn clears what was shown", async () => {
  api.get.mockResolvedValueOnce({ data: payload() }).mockReturnValue(new Promise(() => {}));
  const { rerender } = render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(pillOf(tile("billing"))).toHaveTextContent("Configured");
  mockUser = { id: "manager-elsewhere", role: "barn_manager", barn_id: "another-barn" };
  rerender(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(screen.queryByText("Payouts are set up")).toBeNull();
  expect(tile("billing")).toHaveTextContent("Checking…");
});

test("a count that could not be read says so, never 0", async () => {
  const body = payload();
  body.counts.horses = { count: null, state: "unknown", as_of: AS_OF };
  api.get.mockResolvedValue({ data: body });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(tile("horses")).toHaveTextContent("The count could not be read");
  expect(tile("horses")).not.toHaveTextContent("0 horses");
  expect(pillOf(tile("horses"))).toHaveTextContent("Unknown");
});

test("while the read is out each area says it is checking, with no state", async () => {
  api.get.mockReturnValue(new Promise(() => {}));
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(tile("billing")).toHaveTextContent("Checking…");
  expect(pillOf(tile("billing"))).toBeNull();
  expect(document.querySelector("[data-tone='success']")).toBeNull();
});

test("a failed read makes every area unknown with the time it was tried, and Try again reads again", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockResolvedValue({ data: payload() });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  for (const id of ["billing", "documents", "permissions"]) {
    expect(pillOf(tile(id))).toHaveTextContent("Unknown");
    expect(within(tile(id)).getByTestId(`readiness-${id}-as-of`)).toHaveTextContent(/Checked/);
  }
  expect(tile("horses")).toHaveTextContent("The count could not be read");
  expect(document.querySelector("[data-tone='success']")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await settle();
  expect(pillOf(tile("billing"))).toHaveTextContent("Configured");
});

test("an area missing from the answer is unknown, never assumed", async () => {
  const body = payload();
  delete body.areas.documents;
  api.get.mockResolvedValue({ data: body });
  render(<FacilityReadinessPanel progress={{}} steps={[]} />);
  await settle();
  expect(pillOf(tile("documents"))).toHaveTextContent("Unknown");
});
