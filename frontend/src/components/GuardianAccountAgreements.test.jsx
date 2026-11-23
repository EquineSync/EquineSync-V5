import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import GuardianAccountAgreements, { GuardianAgreementLanding } from "./GuardianAccountAgreements";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "guardian1" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

test("each rider has independent unchecked agreements, and only that rider is submitted", async () => {
  api.get.mockResolvedValue({ data: { requests: [
    { consent_id: "consent1", student_id: "one", name: "One" },
    { consent_id: "consent2", student_id: "two", name: "Two" },
  ] } });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<GuardianAccountAgreements />);
  await screen.findByText("Account agreement for One");
  const buttons = screen.getAllByRole("button", { name: "Agree for this rider" });
  expect(buttons[0]).toBeDisabled();
  fireEvent.click(screen.getByTestId("guardian-consent1-accept-terms"));
  expect(buttons[0]).toBeDisabled();
  fireEvent.click(screen.getByTestId("guardian-consent1-accept-privacy"));
  expect(buttons[0]).toBeEnabled();
  expect(buttons[1]).toBeDisabled();
  fireEvent.click(buttons[0]);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/student-profiles/one/account-agreements/consent1",
    { accept_terms: true, accept_privacy: true, terms_version: "2026-09-14", privacy_version: "2026-09-14" }));
  expect(await screen.findByText("Account agreement for Two")).toBeVisible();
  await waitFor(() => expect(screen.queryByText("Account agreement for One")).toBeNull());
});

test("two invitations for one rider are approved separately from the guardian dashboard", async () => {
  api.get.mockResolvedValue({ data: { requests: [
    { invite_id: "west", student_id: "one", name: "One", barn_name: "West Barn", role: "rider" },
    { invite_id: "east", student_id: "one", name: "One", barn_name: "East Barn", role: "rider" },
  ] } });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<GuardianAccountAgreements />);
  await screen.findByText("Invitation to West Barn for One");
  expect(screen.getAllByText("Invited role: Rider")).toHaveLength(2);
  expect(screen.getAllByRole("checkbox", { name: /for One.*Terms of Service/i })).toHaveLength(2);
  expect(screen.getByText("Invitation to East Barn for One")).toBeVisible();
  fireEvent.click(screen.getByTestId("guardian-west-accept-terms"));
  fireEvent.click(screen.getByTestId("guardian-west-accept-privacy"));
  const buttons = screen.getAllByRole("button", { name: "Agree for this rider" });
  expect(buttons[1]).toBeDisabled();
  fireEvent.click(buttons[0]);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/student-profiles/one/invitation-agreements/west",
    { accept_terms: true, accept_privacy: true, terms_version: "2026-09-14", privacy_version: "2026-09-14" }));
  await waitFor(() => expect(screen.queryByText("Invitation to West Barn for One")).toBeNull());
  expect(screen.getByText("Invitation to East Barn for One")).toBeVisible();
});

test("a qualifying guardian has their agreement beside their normal trainer dashboard", async () => {
  api.get.mockResolvedValue({ data: { requests: [
    { consent_id: "trainer-parent", student_id: "one", name: "My Rider" },
  ] } });
  render(<MemoryRouter initialEntries={["/dashboard/trainer"]}><Routes>
    <Route element={<GuardianAgreementLanding />}>
      <Route path="/dashboard/trainer" element={<h1>Trainer dashboard</h1>} />
    </Route>
  </Routes></MemoryRouter>);
  expect(screen.getByRole("heading", { name: "Trainer dashboard" })).toBeVisible();
  expect(await screen.findByText("Account agreement for My Rider")).toBeVisible();
});
