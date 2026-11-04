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

test("an admission names its person even when they are no longer in the invite list", async () => {
  api.get.mockResolvedValue({ data: { programs: [{ ...facility, can_operate: true,
    admissions: [{ id: "a1", user_id: "gone-1", name: "Gwen", state: "approved", qualifications: [] }] }],
    members: [], unavailable: {} } });
  render(<CommunityHelpProgramsCard userId="mgr" />);
  expect(await screen.findByTestId("admission-gone-1")).toHaveTextContent("Gwen");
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

// FF-22-R007 (founder, 27 Oct): members claim labels; operators confirm; only confirmed, unexpired labels count.
test("an operator confirms a claimed label and switches the starter list on", async () => {
  api.get.mockResolvedValue({ data: { programs: [{ ...facility, can_operate: true, labels: ["Safe around hoses"], starter_list: false,
    admissions: [{ id: "a1", user_id: "owner-1", state: "approved", qualifications: [], qualifications_version: 2, eligible_labels: [],
      qualification_records: [{ label: "Safe around hoses", confirmed: null, declined: null,
        pending: { expires_on: "2099-01-01", evidence: "Card 4411" } }] }] }],
    members: [{ id: "owner-1", name: "Olive" }], starter_labels: ["First aid/CPR"], unavailable: {} } });
  api.put.mockResolvedValue({ data: {} });
  api.post.mockResolvedValue({ data: {} });
  render(<CommunityHelpProgramsCard userId="mgr" />);
  expect(await screen.findByTestId("qualification-Safe around hoses")).toHaveTextContent("waiting for review");
  expect(screen.getByTestId("qualification-Safe around hoses")).toHaveTextContent("Card 4411");
  fireEvent.click(screen.getByText("Confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/community-help/programs/admissions", expect.objectContaining({
    user_id: "owner-1", action: "confirm_qualification", label: "Safe around hoses", qualifications_version: 2, from_claim: true })));
  fireEvent.click(screen.getByTestId("program-starter-facility"));
  fireEvent.click(screen.getByText("Save program rules"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/community-help/programs/rules", expect.objectContaining({ starter_list: true })));
});

test("a member asks to confirm a label and sees an expired one as expired", async () => {
  api.get.mockResolvedValue({ data: { programs: [{ ...facility, join_mode: "open", can_operate: false, labels: ["Safe around hoses", "Lunging"],
    my_admission: { state: "approved", qualifications_version: 1, eligible_labels: [],
      qualification_records: [{ label: "Lunging", confirmed: { expires_on: "2020-01-01" }, pending: null, declined: null }] } }],
    members: [], unavailable: {} } });
  api.post.mockResolvedValue({ data: {} });
  render(<CommunityHelpProgramsCard userId="owner-1" />);
  expect(await screen.findByTestId("qualification-Lunging")).toHaveTextContent("expired 2020-01-01");
  fireEvent.change(screen.getByLabelText("I hold"), { target: { value: "Safe around hoses" } });
  fireEvent.change(screen.getByLabelText("Evidence (optional)"), { target: { value: "Course card" } });
  fireEvent.click(screen.getByText("Ask to confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/community-help/programs/admissions", expect.objectContaining({
    user_id: "owner-1", action: "claim_qualification", label: "Safe around hoses", evidence: "Course card", expires_on: null })));
});
