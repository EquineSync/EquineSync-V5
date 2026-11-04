// FF-18-R004: management or a trainer names who can change turnout plans for them. The route had no screen.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import TurnoutDesigneesCard from "./TurnoutDesigneesCard";

const PEOPLE = [{ id: "g1", name: "Gus", role: "groom" }, { id: "w1", name: "Wren", role: "working_student" }];
const serve = (rows = [], people = PEOPLE) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/people") ? people : rows }));

beforeEach(() => jest.resetAllMocks());

test("shows nothing with the switch off or for someone who can't designate", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<TurnoutDesigneesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("adds someone the server offers, and they leave the choices", async () => {
  let rows = [];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/people") ? PEOPLE : rows }));
  api.post.mockImplementation(async () => { rows = [{ user_id: "g1", name: "Gus", designated_by: "m1" }]; return { data: {} }; });
  render(<TurnoutDesigneesCard />);
  fireEvent.change(await screen.findByTestId("turnout-designee-pick"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("turnout-designee-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/turnout-plans/designees", { user_id: "g1" }));
  expect(await screen.findByTestId("turnout-designee-g1")).toHaveTextContent("Gus");
  expect(screen.queryByRole("option", { name: "Gus (groom)" })).not.toBeInTheDocument();
});

test("ends a designation, and someone named twice shows once", async () => {
  serve([{ user_id: "g1", name: "Gus", designated_by: "m1" }, { user_id: "g1", name: "Gus", designated_by: "t1" }]);
  api.post.mockResolvedValue({ data: {} });
  render(<TurnoutDesigneesCard />);
  fireEvent.click(await screen.findByTestId("turnout-designee-end-g1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/turnout-plans/designees", { user_id: "g1", revoke: true }));
  expect(screen.getAllByTestId("turnout-designee-g1")).toHaveLength(1);
});

test("a refusal says why and rereads the list", async () => {
  serve([{ user_id: "g1", name: "Gus" }]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "There is no designation of that person for you to end." } } });
  render(<TurnoutDesigneesCard />);
  fireEvent.click(await screen.findByTestId("turnout-designee-end-g1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("There is no designation of that person for you to end."));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/turnout-plans/designees")).toHaveLength(2));
});

test("with nobody to add, it says so", async () => {
  serve([], []);
  render(<TurnoutDesigneesCard />);
  expect(await screen.findByTestId("turnout-designee-none")).toBeInTheDocument();
});
