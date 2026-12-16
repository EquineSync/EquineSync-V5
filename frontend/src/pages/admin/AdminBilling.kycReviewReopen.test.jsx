// An account opened again while a review of it is unconfirmed: until the server has answered, whether this reader may
// record reviews is not known, which is not the same as no. Kept apart from AdminBilling.kycReviews.test.jsx.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), put: jest.fn(), post: jest.fn() }, parseDate: (v) => new Date(v),
}));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const CASEY = "/admin/billing/kyc/accounts/individual/u1";
const SAM = "/admin/billing/kyc/accounts/practice/p2";
const account = { status: "eligible", has_account: true, review_enabled: true, payouts: [], eligibility: {}, reviews: [] };
const casey = { ...account, id: "u1", full_name: "Casey Vet" };
const id = (name) => screen.getByTestId(`admin-billing-kyc-review-${name}`);

function stillOffered() {
  expect(id("send")).toHaveTextContent("Check again");
  expect(id("notice")).toHaveTextContent("Your review is not confirmed yet");
  expect(screen.queryByText(/can no longer record reviews/)).not.toBeInTheDocument();
}

test("an unconfirmed review still offers its check while its account is read again, and after that read fails", async () => {
  let caseyRead = () => Promise.resolve({ data: casey });
  api.get.mockImplementation((url) => {
    if (url === CASEY) return caseyRead();
    if (url === SAM) return Promise.resolve({ data: { ...account, id: "p2", full_name: "Sam Practice" } });
    if (url !== "/admin/billing/kyc/accounts") return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
    return Promise.resolve({ data: { items: [
      { kind: "individual", id: "u1", full_name: "Casey Vet", status: "eligible", payouts: {} },
      { kind: "practice", id: "p2", full_name: "Sam Practice", status: "eligible", payouts: {} },
    ] } });
  });
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-detail");
  fireEvent.change(id("outcome"), { target: { value: "cleared" } });
  fireEvent.change(id("note"), { target: { value: "Looked at the account" } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await userEvent.click(id("send"));
  await waitFor(() => expect(id("send")).toHaveTextContent("Check again"));
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-p2"));
  await waitFor(() => expect(screen.getByTestId("admin-billing-kyc-detail")).toHaveTextContent("Sam Practice"));

  let fail;
  caseyRead = () => new Promise((_, reject) => { fail = reject; });
  await userEvent.click(screen.getByTestId("admin-billing-kyc-open-u1"));
  await screen.findByTestId("admin-billing-kyc-reviews-unread");
  stillOffered();
  await act(async () => { fail(new Error("Network Error")); });
  stillOffered();
});
