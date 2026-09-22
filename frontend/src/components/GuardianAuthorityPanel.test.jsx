// G1 WS-E (HLF-114): a manager restricts a guardian's lesson authority with a reason and an order reference.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import GuardianAuthorityPanel from "./GuardianAuthorityPanel";

test("restricts the LESSON_PARTICIPATION scope with a reason and reference", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/student-profiles") return Promise.resolve({ data: [{ id: "s1", full_name: "Tina Teen" }] });
    if (url === "/student-profiles/s1/guardian-links") return Promise.resolve({ data: { authority_scopes: ["COMMUNICATION", "LESSON_PARTICIPATION"], links: [{ id: "l1", status: "active", guardian_name: "Pat Parent", relationship: "parent", is_primary: true, restricted_scopes: [], disputed: false }] } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
  render(<GuardianAuthorityPanel />);
  fireEvent.change(await screen.findByTestId("guardian-authority-student"), { target: { value: "s1" } });
  expect(await screen.findByTestId("guardian-link-l1")).toHaveTextContent("Full authority");
  fireEvent.click(screen.getByTestId("guardian-link-restrict-l1"));
  expect(screen.getByTestId("guardian-link-restrict-confirm-l1")).toBeDisabled();
  fireEvent.click(screen.getByTestId("guardian-scope-LESSON_PARTICIPATION"));
  fireEvent.change(screen.getByTestId("guardian-link-reason-l1"), { target: { value: "Court order limits lesson decisions" } });
  fireEvent.change(screen.getByTestId("guardian-link-evidence-l1"), { target: { value: "FC-2026-0912" } });
  fireEvent.click(screen.getByTestId("guardian-link-restrict-confirm-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/student-profiles/s1/guardian-links/l1/restrict", { restricted_scopes: ["LESSON_PARTICIPATION"], disputed: false, reason: "Court order limits lesson decisions", evidence_reference: "FC-2026-0912" }));
});
