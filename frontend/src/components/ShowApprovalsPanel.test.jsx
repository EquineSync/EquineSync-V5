// FF-07-R002 slice S: the owner's approval to take a leased horse to a show (founder, 3 Nov 2026).
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockUser = { id: "lessee-1", role: "horse_owner" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

import { toast } from "sonner";
import { api } from "../lib/api";
import ShowApprovalsPanel from "./ShowApprovalsPanel";

const WORDING = "When the lessee enters this horse in a show, the show organizer receives the owner's name.";
const show = { name: "County Fair", starts_on: "2030-05-06", ends_on: "2030-05-07", location: "Fairgrounds" };
const requested = { id: "sa_1", lessee_user_id: "lessee-1", show, status: "requested", organizer_contact: null };
const approved = { ...requested, id: "sa_2", status: "approved",
                   organizer_contact: { name: "Olive", kind: "phone", value: "+15550100" } };

function listing(items, { owner = false, canRequest = false } = {}) {
  api.get.mockResolvedValue({ data: { items, viewer_is_owner: owner, can_request: canRequest, disclosure_wording: WORDING } });
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset().mockResolvedValue({ data: { approval: {} } }); toast.success.mockReset(); toast.error.mockReset(); });

test("the lessee asks for a show, each attempt with its own request id", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([], { canRequest: true });
  render(<ShowApprovalsPanel horseId="h1" />);
  await userEvent.type(await screen.findByTestId("show-approval-name"), "County Fair");
  await userEvent.type(screen.getByTestId("show-approval-starts"), "2030-05-06");
  await userEvent.click(screen.getByTestId("show-approval-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horses/h1/show-approvals");
  expect(body).toMatchObject({ name: "County Fair", starts_on: "2030-05-06", ends_on: "2030-05-06" });
  await userEvent.type(screen.getByTestId("show-approval-name"), "County Fair");
  await userEvent.type(screen.getByTestId("show-approval-starts"), "2030-05-06");
  await userEvent.click(screen.getByTestId("show-approval-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(body.request_id);
});

test("the owner approves only after agreeing to the disclosure, with the contact chosen", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([requested], { owner: true });
  render(<ShowApprovalsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("show-approval-approve-sa_1"));
  expect(screen.getByTestId("show-approval-confirm")).toHaveTextContent(WORDING);
  expect(screen.getByTestId("show-approval-confirm-approve")).toBeDisabled();
  await userEvent.click(screen.getByTestId("show-approval-agree"));
  await userEvent.click(screen.getByTestId("show-approval-contact-phone"));
  await userEvent.click(screen.getByTestId("show-approval-confirm-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/show-approvals/sa_1/decide",
    { approve: true, agree_disclosure: true, contact_kind: "phone" }));
  expect(screen.queryByTestId("show-approval-withdraw-sa_1")).not.toBeInTheDocument();
});

test("an approval shows the contact for the organizer; the lessee withdraws and the owner revokes", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([approved]);
  const { unmount } = render(<ShowApprovalsPanel horseId="h1" />);
  expect(await screen.findByTestId("show-approval-contact-sa_2")).toHaveTextContent("Olive · +15550100");
  expect(screen.queryByTestId("show-approval-revoke-sa_2")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Withdraw the request for County Fair" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/show-approvals/sa_2/withdraw", undefined));
  unmount();
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([approved], { owner: true });
  render(<ShowApprovalsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("show-approval-revoke-sa_2"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/show-approvals/sa_2/revoke", {}));
});

test("a closed request reads why, and the panel hides while off or says when loading failed", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([{ ...requested, id: "sa_3", status: "lease_ended" }], { owner: true });
  const first = render(<ShowApprovalsPanel horseId="h1" />);
  await userEvent.click(await screen.findByText(/Earlier requests/));
  expect(screen.getByTestId("show-approval-sa_3")).toHaveTextContent("closed: the lease ended");
  expect(screen.queryByTestId("show-approval-approve-sa_3")).not.toBeInTheDocument();
  first.unmount();
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container, unmount } = render(<ShowApprovalsPanel horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
  unmount();
  api.get.mockRejectedValue({ response: { status: 500 } });
  render(<ShowApprovalsPanel horseId="h1" />);
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
});

test("the owner may approve sharing no contact, without the disclosure agreement", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([requested], { owner: true });
  render(<ShowApprovalsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("show-approval-approve-sa_1"));
  await userEvent.click(screen.getByTestId("show-approval-contact-none"));
  expect(screen.queryByTestId("show-approval-agree")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("show-approval-confirm-approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/show-approvals/sa_1/decide",
    { approve: true, contact_kind: "none" }));
});

test("a show that is over offers no revoke", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([{ ...approved, show: { ...show, starts_on: "2001-01-01", ends_on: "2001-01-02" }, organizer_contact: null }], { owner: true });
  render(<ShowApprovalsPanel horseId="h1" />);
  await screen.findByTestId("show-approval-sa_2");
  expect(screen.queryByTestId("show-approval-revoke-sa_2")).not.toBeInTheDocument();
});
