import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import MyLessons from "./MyLessons";
import Lessons from "./Lessons";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { resetRiderPracticeAvailable } from "../lib/riderPracticeCapability";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null }, fmtDate: x => x, fmtTime: x => x, track: jest.fn() }));
jest.mock("../components/TrainerPackagesPanel", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../hooks/useProtectedDraft", () => () => ({ ready: true, status: "ready", guardLeave: f => f() }));

const rider = { id: "r1", name: "Casey Rider" };
beforeEach(() => { jest.clearAllMocks(); resetRiderPracticeAvailable(); });

test.each([true, false])("FF-16-R001 family finds only its linked rider when practice is available (%s)", async offered => {
  useAuth.mockReturnValue({ user: { id: "reader", role: "parent", barn_id: "b" } });
  api.get.mockResolvedValue({ data: { riders: [rider], lessons: [], allowances: [], practice_available: offered } });
  render(<MemoryRouter><MyLessons /></MemoryRouter>);
  await screen.findByRole("heading", { name: rider.name });
  const link = screen.queryByRole("link", { name: /rider profile/i });
  if (offered) expect(link).toHaveAttribute("href", "/rider-profiles/r1");
  else expect(link).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/riders");
});

test.each([true, false])("FF-16-R001 staff Lessons roster follows the server's practice switch (%s)", async offered => {
  useAuth.mockReturnValue({ user: { id: "t", role: "trainer", barn_id: "b" } });
  let settle;
  const capability = new Promise(resolve => { settle = resolve; });
  api.get.mockImplementation(async url => {
    if (url === "/practice/available") {
      if (!await capability) throw { response: { status: 404 } };
      return { data: { available: true } };
    }
    if (url.startsWith("/editor-sources/")) return { data: { source_version: "v" } };
    if (url === "/riders") return { data: [{ id: "r1", full_name: rider.name }] };
    return { data: [] };
  });
  render(<MemoryRouter><Lessons /></MemoryRouter>);
  await screen.findByText(rider.name, { selector: "div" });
  await act(async () => settle(offered));
  if (offered) expect(screen.queryByRole("link", { name: /rider profile/i })).toHaveAttribute("href", "/rider-profiles/r1");
  else expect(screen.queryByRole("link", { name: /rider profile/i })).not.toBeInTheDocument();
});
