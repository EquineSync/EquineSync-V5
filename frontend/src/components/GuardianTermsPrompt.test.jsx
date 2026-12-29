// #1587 PR 4 (IDENTITY_FEATURES=guardian_terms): a guardian agrees to the Terms of Service and Privacy Policy for each
// child with their own login, one row each, with its own boxes. A reminder, never a hold.
import React from "react";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const mockAuth = { user: { id: "parent_pat", guardian_terms: true } };
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import GuardianTermsPrompt, { GUARDIAN_TERMS_FALLBACK, GUARDIAN_TERMS_INTRO } from "./GuardianTermsPrompt";

const AVA = { student_profile_id: "sp_ava", name: "Ava", state: "none" };
const BEN = { student_profile_id: "sp_ben", name: "Ben", state: "older", agreed_terms_version: "2026-01-01",
  agreed_privacy_version: "2026-02-02" };
const listing = (items) => ({ data: { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION, items } });

function show() {
  return render(<MemoryRouter><GuardianTermsPrompt /></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  mockAuth.user = { id: "parent_pat", guardian_terms: true };
  try { sessionStorage.clear(); } catch { /* jsdom */ }
  api.get.mockResolvedValue(listing([AVA]));
  api.post.mockResolvedValue(listing([]));
});

test("with the switch off the account read doesn't say so, and nothing is asked for", async () => {
  mockAuth.user = { id: "parent_pat" };
  show();
  await new Promise((r) => setTimeout(r, 0));
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull();
});

test("a guardian with no child to agree for sees nothing", async () => {
  api.get.mockResolvedValue(listing([]));
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/me/guardian-terms"));
  expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull();
});

test("one child is named, and agreeing sends both yeses and the versions shown", async () => {
  show();
  const prompt = await screen.findByTestId("guardian-terms-prompt");
  expect(prompt).toHaveTextContent("Agree to the Terms of Service and Privacy Policy for Ava's Account");
  expect(prompt).toHaveTextContent(GUARDIAN_TERMS_INTRO);
  expect(GUARDIAN_TERMS_INTRO).toContain("Nothing about their login changes while you decide.");
  fireEvent.click(screen.getByTestId("guardian-terms-toggle"));
  const row = screen.getByTestId("guardian-terms-row-sp_ava");
  expect(within(row).getByTestId("guardian-terms-state-sp_ava")).toHaveTextContent("Not agreed yet");
  expect(within(row).getByRole("link", { name: "Terms of Service" })).toHaveAttribute("href", "/terms");
  expect(within(row).getByRole("link", { name: "Privacy Policy" })).toHaveAttribute("href", "/privacy");
  const agree = within(row).getByRole("button", { name: "Agree for Ava" });
  expect(agree).toBeDisabled();
  fireEvent.click(within(row).getByLabelText(new RegExp(`Terms of Service \\(version ${TERMS_VERSION}\\) for Ava`)));
  expect(agree).toBeDisabled();
  fireEvent.click(within(row).getByLabelText(new RegExp(`Privacy Policy \\(version ${PRIVACY_VERSION}\\) for Ava`)));
  expect(agree).toBeEnabled();
  fireEvent.click(agree);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/me/guardian-terms/sp_ava", {
    accept_terms: true, accept_privacy: true, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
  }));
  await waitFor(() => expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull());
});

test("each child has its own boxes, and an earlier agreement says so in words", async () => {
  api.get.mockResolvedValue(listing([AVA, BEN]));
  show();
  expect(await screen.findByTestId("guardian-terms-prompt"))
    .toHaveTextContent("Agree to the Terms of Service and Privacy Policy for Your Children's Accounts");
  fireEvent.click(screen.getByTestId("guardian-terms-toggle"));
  expect(screen.getByTestId("guardian-terms-state-sp_ben")).toHaveTextContent("Agreed to an earlier version");
  const ava = screen.getByTestId("guardian-terms-row-sp_ava");
  const ben = screen.getByTestId("guardian-terms-row-sp_ben");
  fireEvent.click(within(ava).getByLabelText(/Terms of Service .* for Ava/));
  fireEvent.click(within(ava).getByLabelText(/Privacy Policy .* for Ava/));
  expect(within(ava).getByRole("button", { name: "Agree for Ava" })).toBeEnabled();
  expect(within(ben).getByRole("button", { name: "Agree for Ben" })).toBeDisabled();
});

const REFUSALS = {
  409: { code: "legal_versions_changed", message: "We couldn't confirm you were shown the current Terms of Service and Privacy Policy. Reload the page, or update the app, to read them, then agree again." },
  404: { code: "guardian_terms_not_listed", message: "This child isn't on your list. Reload the page to see the current list." },
};

function agreeForAva() {
  const row = screen.getByTestId("guardian-terms-row-sp_ava");
  fireEvent.click(within(row).getByLabelText(/Terms of Service .* for Ava/));
  fireEvent.click(within(row).getByLabelText(/Privacy Policy .* for Ava/));
  fireEvent.click(within(row).getByRole("button", { name: "Agree for Ava" }));
}

test.each([404, 409])("a %s refusal keeps the server's words in the reminder after the list is read again without the child", async (status) => {
  api.post.mockRejectedValue({ response: { status, data: { detail: REFUSALS[status] } } });
  api.get.mockResolvedValueOnce(listing([AVA])).mockResolvedValueOnce(listing([]));
  show();
  fireEvent.click(await screen.findByTestId("guardian-terms-toggle"));
  agreeForAva();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByTestId("guardian-terms-row-sp_ava")).toBeNull());
  expect(screen.getByTestId("guardian-terms-prompt")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(REFUSALS[status].message);
});

test("a refusal's words stay above the list when another child is still listed", async () => {
  api.post.mockRejectedValue({ response: { status: 404, data: { detail: REFUSALS[404] } } });
  api.get.mockResolvedValueOnce(listing([AVA, BEN])).mockResolvedValueOnce(listing([BEN]));
  show();
  fireEvent.click(await screen.findByTestId("guardian-terms-toggle"));
  agreeForAva();
  await waitFor(() => expect(screen.queryByTestId("guardian-terms-row-sp_ava")).toBeNull());
  expect(screen.getByTestId("guardian-terms-row-sp_ben")).toBeInTheDocument();
  expect(screen.getByTestId("guardian-terms-notice")).toHaveTextContent(REFUSALS[404].message);
});

test("a list that can't be read again keeps what was on screen", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: REFUSALS[409] } } });
  api.get.mockResolvedValueOnce(listing([AVA])).mockRejectedValueOnce({ response: { status: 503 } });
  show();
  fireEvent.click(await screen.findByTestId("guardian-terms-toggle"));
  agreeForAva();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId("guardian-terms-row-sp_ava")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(REFUSALS[409].message);
});

test("a list that can't be read the first time shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 503 } });
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull();
});

test("a failure with no words of its own says it couldn't confirm the agreement, and keeps the boxes", async () => {
  // True whether or not the agreement was written: a list read after a recorded agreement can fail too (#1587
  // comment 7866281758).
  expect(GUARDIAN_TERMS_FALLBACK).toBe("We couldn't confirm your agreement. Reload the page to see whether it was recorded.");
  api.post.mockRejectedValue({ response: { status: 503 } });
  show();
  fireEvent.click(await screen.findByTestId("guardian-terms-toggle"));
  const row = screen.getByTestId("guardian-terms-row-sp_ava");
  fireEvent.click(within(row).getByLabelText(/Terms of Service .* for Ava/));
  fireEvent.click(within(row).getByLabelText(/Privacy Policy .* for Ava/));
  fireEvent.click(within(row).getByRole("button", { name: "Agree for Ava" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(GUARDIAN_TERMS_FALLBACK);
  expect(within(row).getByRole("button", { name: "Agree for Ava" })).toBeEnabled();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("Later hides the reminder for this visit", async () => {
  show();
  fireEvent.click(await screen.findByTestId("guardian-terms-later"));
  expect(screen.queryByTestId("guardian-terms-prompt")).toBeNull();
  expect(sessionStorage.getItem("guardian-terms-prompt-hidden")).toBe("1");
});
