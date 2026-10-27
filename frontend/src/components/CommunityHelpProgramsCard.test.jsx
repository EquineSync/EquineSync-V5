// FF-23-R001 / QR-080: operators choose how members join; members ask, accept or withdraw.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import CommunityHelpProgramsCard from "./CommunityHelpProgramsCard";

const facility = { scope: "facility", trainer_user_id: null, join_mode: "request", qualifications: ["Safe around hoses"],
  task_requirements: { water_refill: ["Safe around hoses"] }, version: 3 };

beforeEach(() => jest.resetAllMocks());

test("renders nothing when the switch is off", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<CommunityHelpProgramsCard userId="u1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("an operator saves the join mode and approves a request", async () => {
  api.get.mockResolvedValue({ data: { programs: [{ ...facility, can_operate: true,
    admissions: [{ id: "a1", user_id: "owner-1", state: "requested", qualifications: [] }] }],
    members: [{ id: "owner-1", name: "Olive" }], unavailable: {} } });
  api.put.mockResolvedValue({ data: {} });
  api.post.mockResolvedValue({ data: {} });
  render(<CommunityHelpProgramsCard userId="mgr" />);
  fireEvent.change(await screen.findByTestId("program-mode-facility"), { target: { value: "invitation" } });
  fireEvent.click(screen.getByText("Save program rules"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/community-help/programs/rules", expect.objectContaining({
    scope: "facility", version: 3, join_mode: "invitation", task_requirements: { water_refill: ["Safe around hoses"] } })));
  fireEvent.click(screen.getByText("Approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/community-help/programs/admissions",
    expect.objectContaining({ user_id: "owner-1", action: "approve" })));
});

test("a member asks to join a request-to-join program", async () => {
  api.get.mockResolvedValue({ data: { programs: [{ ...facility, can_operate: false, my_admission: { state: null } }], members: [], unavailable: {} } });
  api.post.mockResolvedValue({ data: {} });
  render(<CommunityHelpProgramsCard userId="owner-1" />);
  fireEvent.click(await screen.findByText("Ask to join"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/community-help/programs/admissions",
    expect.objectContaining({ user_id: "owner-1", action: "request", scope: "facility" })));
});
