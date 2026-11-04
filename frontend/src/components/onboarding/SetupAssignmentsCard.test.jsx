import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import SetupAssignmentsCard from "./SetupAssignmentsCard";
import { api } from "../../lib/api";

jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr" } }) }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), delete: jest.fn() } }));
const STEPS = [{ id: "horses", label: "Horse Profiles" }, { id: "review", label: "Review & Launch" }, { id: "locations", label: "Locations" }];
const reading = (assignments = []) => ({ data: { assignments, steps: ["locations", "horses"], people: [{ id: "mgr", name: "Morgan", role: "barn_manager" }, { id: "own", name: "Olive", role: "barn_owner" }] } });
beforeEach(() => jest.clearAllMocks());

test("with the switch off it shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<SetupAssignmentsCard steps={STEPS} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("only operational steps are offered, and a person's own are named", async () => {
  api.get.mockResolvedValue(reading([{ step_id: "horses", assignee_user_id: "mgr", assignee_name: "Morgan" }]));
  render(<SetupAssignmentsCard steps={STEPS} />);
  expect(await screen.findByTestId("setup-my-steps")).toHaveTextContent("Yours: Horse Profiles");
  expect(screen.getByTestId("setup-assign-horses")).toHaveValue("mgr");
  expect(screen.queryByTestId("setup-assign-review")).toBeNull();
});

test("choosing someone assigns, and Nobody yet clears", async () => {
  api.get.mockResolvedValue(reading());
  api.put.mockResolvedValue(reading([{ step_id: "locations", assignee_user_id: "own", assignee_name: "Olive" }]));
  api.delete.mockResolvedValue(reading());
  render(<SetupAssignmentsCard steps={STEPS} />);
  fireEvent.change(await screen.findByTestId("setup-assign-locations"), { target: { value: "own" } });
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/onboarding/assignments/locations", { assignee_user_id: "own" }));
  await waitFor(() => expect(screen.getByTestId("setup-assign-locations")).toHaveValue("own"));
  fireEvent.change(screen.getByTestId("setup-assign-locations"), { target: { value: "" } });
  await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/onboarding/assignments/locations"));
});

test("a failed save and a failed read keep the card and say so", async () => {
  api.get.mockResolvedValueOnce(reading()).mockRejectedValue(new Error("offline"));
  api.put.mockRejectedValue(new Error("offline"));
  render(<SetupAssignmentsCard steps={STEPS} />);
  fireEvent.change(await screen.findByTestId("setup-assign-horses"), { target: { value: "own" } });
  expect(await screen.findByTestId("setup-assign-error")).toHaveTextContent("That didn't save");
  expect(screen.getByTestId("setup-assignments")).toBeInTheDocument();
});

test("a save tells the page, so readiness re-reads", async () => {
  api.get.mockResolvedValue(reading());
  api.put.mockResolvedValue(reading([{ step_id: "horses", assignee_user_id: "own", assignee_name: "Olive" }]));
  const onChanged = jest.fn();
  render(<SetupAssignmentsCard steps={STEPS} onChanged={onChanged} />);
  fireEvent.change(await screen.findByTestId("setup-assign-horses"), { target: { value: "own" } });
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
});

test("a refusal is said, and the list re-reads", async () => {
  api.get.mockResolvedValue(reading());
  api.put.mockRejectedValue({ response: { data: { detail: { code: "assignee_not_allowed", message: "Choose someone whose role here already covers setup." } } } });
  render(<SetupAssignmentsCard steps={STEPS} />);
  fireEvent.change(await screen.findByTestId("setup-assign-horses"), { target: { value: "own" } });
  expect(await screen.findByTestId("setup-assign-error")).toHaveTextContent("Choose someone");
  expect(api.get).toHaveBeenCalledTimes(2);
});
