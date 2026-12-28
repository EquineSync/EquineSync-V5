// Turning 18 (#1672): before accepting a billing responsibility, an adult rider with an active guardian link at this
// barn is told that accepting affirms their financial independence, in the words approved on 27 December 2026, with
// the responsibility's start date; with no start date there is no note. The server says when the line applies (GET
// /billing/guardian-access-notice); a failed read hides it.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NOTICE_TIMEOUT_MS } from "../lib/guardianAccessNotice";
import { MemoryRouter } from "react-router-dom";
import MyBills from "./MyBills";
import { api } from "../lib/api";
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
}) }));
const lineFor = (date) => `If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself as of ${date}. A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.`;
const LINE = lineFor("2026-10-01");
const NOTICE = "/billing/guardian-access-notice";
const row = { id: "r1", version: 3, status: "pending", issuer_id: "barn", effective_from: "2026-10-01", source_reference: "Contract 7", source_version: "v2", reviewed_terms: "Monthly lessons at the agreed rate." };
const view = () => <MemoryRouter initialEntries={["/my-bills"]}><MyBills /></MemoryRouter>;
const serve = (notice, { review = true, rows = [row] } = {}) => api.get.mockImplementation((url, config) => {
  if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: false, review_responsibility: review } });
  if (url === "/billing/my-responsibilities") return Promise.resolve({ data: rows });
  if (url === NOTICE) return notice(config);
  return Promise.resolve({ data: [] });
});

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "rider", role: "rider", barn_id: "barn", minor_status: "adult" };
  api.post.mockResolvedValue({ data: {} });
});

test("the rider is told before accepting when the server says the line is true here", async () => {
  serve(async () => ({ data: { show: true } }));
  render(view());
  expect(await screen.findByText(LINE)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Accept Responsibility" })).toBeInTheDocument();
});

test("the line is not shown when the server says it isn't true here", async () => {
  serve(async () => ({ data: { show: false } }));
  render(view());
  await screen.findByRole("button", { name: "Accept Responsibility" });
  await waitFor(() => expect(api.get.mock.calls.map(([path]) => path)).toContain(NOTICE));
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
});

test("a failed read hides the line and the rider can still accept", async () => {
  serve(async () => { throw { response: { status: 503 } }; });
  render(view());
  const button = await screen.findByRole("button", { name: "Accept Responsibility" });
  await waitFor(() => expect(api.get.mock.calls.map(([path]) => path)).toContain(NOTICE));
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/responsibilities/r1/accept",
    { version: 3, accept_responsibility: true }, expect.anything()));
});

test("with no start date, no note is shown and the rider can still accept", async () => {
  serve(async () => ({ data: { show: true } }), { rows: [{ ...row, effective_from: null }] });
  render(view());
  // The review renders only once the notice has been read, so the note's place is settled when the button shows.
  const button = await screen.findByRole("button", { name: "Accept Responsibility" });
  expect(api.get.mock.calls.map(([path]) => path)).toContain(NOTICE);
  expect(screen.queryAllByRole("note").filter((note) => !note.textContent.trim() || note.textContent.includes("If you accept"))).toHaveLength(0);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/responsibilities/r1/accept",
    { version: 3, accept_responsibility: true }, expect.anything()));
});

test("with nothing to review, the line is not asked for", async () => {
  serve(async () => ({ data: { show: true } }), { review: false });
  render(view());
  await screen.findByText("No current billing responsibility is available for this account.");
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain(NOTICE);
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
});

test("each card reads the line for its own responsibility, with its own date", async () => {
  // The server answers for the item named: here, only the second responsibility is the rider's own takeover.
  const second = { ...row, id: "r2", effective_from: "2026-11-15" };
  serve(async (config) => ({ data: { show: config?.params?.responsibility_id === "r2" } }), { rows: [row, second] });
  render(view());
  expect(await screen.findByText(lineFor("2026-11-15"))).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Accept Responsibility" })).toHaveLength(2);
  expect(screen.queryByText(lineFor("2026-10-01"))).not.toBeInTheDocument();
  const asked = api.get.mock.calls.filter(([path]) => path === NOTICE).map(([, config]) => config.params);
  expect(asked).toEqual(expect.arrayContaining([{ responsibility_id: "r1" }, { responsibility_id: "r2" }]));
});

test("a notice read that never answers still lets the review and Accept show, without the line", async () => {
  jest.useFakeTimers();
  try {
    serve(() => new Promise(() => {}));
    render(view());
    await screen.findByRole("button", { name: "Accept Responsibility" }, { timeout: NOTICE_TIMEOUT_MS + 1000 });
    expect(screen.queryByText(LINE)).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});
