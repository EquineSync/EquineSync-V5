// FF-18-R004: management or a trainer names who can change turnout plans for them. Under C72 a designation does nothing.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager" } }) }));
import { api } from "../lib/api";
import { toast } from "sonner";
import TurnoutDesigneesCard from "./TurnoutDesigneesCard";

const PEOPLE = [{ id: "g1", name: "Gus", role: "groom" }, { id: "w1", name: "Wren", role: "working_student" }];
const CAN = { enabled: true, can_designate: true, superseded: false };
const serve = (rows = [], people = PEOPLE, caps = CAN) => api.get.mockImplementation((url) => Promise.resolve({
  data: url.endsWith("/capabilities") ? caps : url.endsWith("/people") ? people : rows }));
const MINE = { user_id: "g1", name: "Gus", designated_by: "m1", designated_by_role: "barn_manager" };
const THEIRS = { user_id: "g1", name: "Gus", designated_by: "t1", designated_by_role: "trainer" };

beforeEach(() => jest.resetAllMocks());

test.each([[{ enabled: false, can_designate: false, superseded: false }, "the switch off"],
  [{ enabled: true, can_designate: false, superseded: false }, "someone who can't designate"],
  [{ enabled: true, can_designate: true, superseded: true }, "C72 on, where a designation does nothing"]])("%j: shows nothing and reads no list (%s)", async (caps) => {
  serve([], PEOPLE, caps);
  const { container } = render(<TurnoutDesigneesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("adds someone the server offers, and they leave the choices", async () => {
  let rows = [];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? CAN : url.endsWith("/people") ? PEOPLE : rows }));
  api.post.mockImplementation(async () => { rows = [MINE]; return { data: {} }; });
  render(<TurnoutDesigneesCard />);
  fireEvent.change(await screen.findByTestId("turnout-designee-pick"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("turnout-designee-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/turnout-plans/designees", { user_id: "g1" }));
  expect(await screen.findByTestId("turnout-designee-g1-m1")).toHaveTextContent("Gus");
  expect(screen.queryByRole("option", { name: "Gus (groom)" })).not.toBeInTheDocument();
});

test("someone a trainer added is shown as theirs, can still be added by a manager, and ending names that row", async () => {
  serve([THEIRS]);
  api.post.mockResolvedValue({ data: {} });
  render(<TurnoutDesigneesCard />);
  expect(await screen.findByTestId("turnout-designee-g1-t1")).toHaveTextContent("Gus, added by a trainer");
  expect(screen.getByRole("option", { name: "Gus (groom)" })).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("turnout-designee-end-g1-t1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/turnout-plans/designees", { user_id: "g1", designated_by: "t1", revoke: true }));
});

test("a refusal says why and rereads the list", async () => {
  serve([MINE]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "There is no designation of that person for you to end." } } });
  render(<TurnoutDesigneesCard />);
  fireEvent.click(await screen.findByTestId("turnout-designee-end-g1-m1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("There is no designation of that person for you to end."));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/turnout-plans/designees")).toHaveLength(2));
});

test("a first read that fails says so, rather than showing an empty card", async () => {
  api.get.mockImplementation((url) => (url.endsWith("/capabilities") ? Promise.resolve({ data: CAN }) : Promise.reject(new Error("offline"))));
  render(<TurnoutDesigneesCard />);
  expect(await screen.findByTestId("turnout-designee-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("turnout-designee-none")).not.toBeInTheDocument();
});

test("a read that fails after a save says so and keeps what's on screen", async () => {
  let fail = false;
  api.get.mockImplementation((url) => (url.endsWith("/capabilities") ? Promise.resolve({ data: CAN })
    : fail ? Promise.reject(new Error("offline")) : Promise.resolve({ data: url.endsWith("/people") ? PEOPLE : [MINE] })));
  api.post.mockImplementation(async () => { fail = true; return { data: {} }; });
  render(<TurnoutDesigneesCard />);
  fireEvent.change(await screen.findByTestId("turnout-designee-pick"), { target: { value: "w1" } });
  fireEvent.click(screen.getByTestId("turnout-designee-add"));
  expect(await screen.findByTestId("turnout-designee-failed")).toBeInTheDocument();
  expect(screen.getByTestId("turnout-designee-g1-m1")).toBeInTheDocument();
});

test("with nobody to add, it says so", async () => {
  serve([], []);
  render(<TurnoutDesigneesCard />);
  expect(await screen.findByTestId("turnout-designee-none")).toBeInTheDocument();
});

test("a trainer reaches it on their dashboard, since their menu doesn't carry the stall map", () => {
  const source = require("fs").readFileSync(require("path").join(__dirname, "../features/dashboards/TrainerDashboard.jsx"), "utf8");
  expect(source).toContain("<TurnoutDesigneesCard />");
});
