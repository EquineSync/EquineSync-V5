import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: value => String(value || ""),
}));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "fictional-manager", barn_id: "fictional-boarding-barn", role: "barn_manager" } }),
}));
jest.mock("../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: () => ({
    status: "ready", ready: true, preserve: async () => true, update: async () => true,
    complete: async () => true, guardLocalLeave: action => action(),
  }),
}));
// Keep the real Quick Add form and submit handler. A native select makes the
// template choice deterministic in jsdom without Radix pointer/layout events.
jest.mock("../components/onboarding/FormPrimitives", () => ({
  Select: ({ label, value, onChange, options }) => (
    <label>
      {label}
      <select value={value} onChange={event => onChange(event.target.value)}>
        <option value="">Choose</option>
        {options.map(option => <option key={option.v} value={option.v}>{option.l}</option>)}
      </select>
    </label>
  ),
}));

beforeEach(() => jest.clearAllMocks());

async function openBoardingRequest(termsEnabled) {
  const type = "boarding_facility_services_agreement";
  const template = { id: "fictional-boarding-template", display_name: "Fictional Boarding Agreement",
    document_type: type, status: "active" };
  const reads = {
    "/document-signatures/document-types": { document_types: { [type]: { display_name: template.display_name } } },
    "/document-signatures/templates": { templates: [template] },
    "/document-signatures/requests": { requests: [], boarding_agreement_terms_enabled: termsEnabled },
    "/document-signatures/providers": {},
    "/document-signatures/docusign-send/mode": { mode: "sandbox", document_types: [type] },
    "/feature-modules/forms-signatures": { records: [] },
  };
  api.get.mockImplementation(async path => ({ data: reads[path] }));
  api.post.mockResolvedValue({ data: { id: "fictional-boarding-request" } });

  render(<FormsSignatures />);
  const open = screen.getByRole("button", { name: "Request" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const form = within(screen.getByTestId("document-request-add-sheet"));
  fireEvent.change(form.getByLabelText("Template"), { target: { value: template.id } });
  fireEvent.change(form.getByLabelText("Subject user ID"), { target: { value: "fictional-adult-owner" } });
  fireEvent.change(form.getByLabelText("Facility countersigner"), { target: { value: "fictional-countersigner" } });
  return { form, template };
}

test("the ordinary boarding request form submits the scheduled fixed term", async () => {
  const { form, template } = await openBoardingRequest(true);
  fireEvent.change(form.getByLabelText(/effective date/i), { target: { value: "2025-10-01" } });
  fireEvent.change(form.getByLabelText(/end date/i), { target: { value: "2026-12-31" } });
  fireEvent.click(form.getByRole("button", { name: "Create request" }));

  await waitFor(() => expect(api.post).toHaveBeenCalledWith(
    "/document-signatures/requests",
    expect.objectContaining({
      template_id: template.id,
      subject_user_id: "fictional-adult-owner",
      facility_countersigner_user_id: "fictional-countersigner",
      boarding_term: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none" },
    }),
    expect.any(Object),
  ));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][1].expires_at).toBeFalsy();
  expect(api.post.mock.calls[0][1].due_at).toBeFalsy();
});

test("a manager can create an undated boarding request while new fixed terms are paused", async () => {
  const { form } = await openBoardingRequest(false);
  expect(form.queryByLabelText(/effective date/i)).toBeNull();
  expect(form.queryByLabelText(/end date/i)).toBeNull();
  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [path, payload] = api.post.mock.calls[0];
  expect(path).toBe("/document-signatures/requests");
  expect(payload.subject_user_id).toBe("fictional-adult-owner");
  expect(payload).not.toHaveProperty("boarding_term");
});
