import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
let mockRestoreDraft;
const mockCompleteDraft = jest.fn(async () => true);
jest.mock("../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: options => {
    if (options.enabled && options.adapter === "quick_add_document_request") {
      mockRestoreDraft = options.onRestore;
    }
    return {
      status: "ready", ready: true, preserve: async () => true, update: async () => true,
      complete: mockCompleteDraft, guardLocalLeave: action => action(),
    };
  },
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

function wireBoarding(termsEnabled, requests = []) {
  const type = "boarding_facility_services_agreement";
  const template = { id: "fictional-boarding-template", display_name: "Fictional Boarding Agreement",
    document_type: type, status: "active" };
  const reads = {
    "/document-signatures/document-types": { document_types: { [type]: { display_name: template.display_name } } },
    "/document-signatures/templates": { templates: [template, { id: "fictional-waiver",
      document_type: "general_liability_waiver", display_name: "Fictional Waiver", status: "active" }] },
    "/document-signatures/requests": { requests, boarding_agreement_terms_enabled: termsEnabled },
    "/document-signatures/providers": {},
    "/document-signatures/docusign-send/mode": { mode: "sandbox", document_types: [type] },
    "/feature-modules/forms-signatures": { records: [] },
  };
  api.get.mockImplementation(async path => ({ data: reads[path] }));
  api.post.mockResolvedValue({ data: { id: "fictional-boarding-request" } });
  return template;
}

async function openBoardingRequest(termsEnabled) {
  const template = wireBoarding(termsEnabled);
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

test("dated boarding entry leaves age eligibility to the server's adult record", async () => {
  const { form } = await openBoardingRequest(true);
  fireEvent.change(form.getByLabelText("Minor status"), { target: { value: "minor_13_to_17" } });
  fireEvent.change(form.getByLabelText(/effective date/i), { target: { value: "2025-10-01" } });
  fireEvent.change(form.getByLabelText(/end date/i), { target: { value: "2026-12-31" } });
  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(
    "/document-signatures/requests",
    expect.objectContaining({
      subject_user_id: "fictional-adult-owner",
      boarding_term: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none" },
    }),
    expect.any(Object),
  ));
});

test("ordinary Send confirms the exact dates and named signing pair", async () => {
  const id = "fictional-boarding-request";
  wireBoarding(true, [{
    id, display_name: "Fictional Boarding Agreement", document_type: "boarding_facility_services_agreement",
    status: "draft", minor_status: "adult", workflow_kind: "provider_signature",
    signer_roles: ["subject", "facility_countersigner"],
    boarding_offer: {
      effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
      subject_name: "Fictional Adult Owner", countersigner_name: "Fictional Countersigner",
    },
  }]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", { name: /Send for signature/ }));
  const confirmation = screen.getByRole("group", { name: /Send for signature/ });
  expect(confirmation).toHaveTextContent("Fictional Adult Owner");
  expect(confirmation).toHaveTextContent("Fictional Countersigner");
  expect(confirmation).toHaveTextContent(/2025-10-01|Oct(?:ober)?[. ]+1,? 2025/);
  expect(confirmation).toHaveTextContent(/2026-12-31|Dec(?:ember)?[. ]+31,? 2026/);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(within(confirmation).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(
    `/document-signatures/requests/${id}/docusign-send`, {},
  ));
});

test("retry confirmation distinguishes the earlier countersigner from a possible fresh send", async () => {
  const term = { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
    subject_name: "Fictional Adult Owner" };
  wireBoarding(true, [{
    id: "fictional-retry", display_name: "Fictional Boarding Agreement", document_type: "boarding_facility_services_agreement",
    status: "draft", minor_status: "adult", workflow_kind: "provider_signature",
    boarding_offer: { ...term, recovery: true, countersigner_name: "Fictional First Manager",
      fresh_offer: { ...term, countersigner_name: "Fictional Second Manager" } },
  }]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", { name: /Send for signature/ }));
  const confirmation = screen.getByRole("group", { name: /Send for signature/ });
  expect(confirmation).toHaveTextContent(/earlier attempt.*Fictional First Manager countersigns/i);
  expect(confirmation).toHaveTextContent(/if a new send is needed.*Fictional Second Manager countersigns/i);
});

test("a recovered dated request stays intact while new fixed terms are paused", async () => {
  const { form, template } = await openBoardingRequest(false);
  act(() => mockRestoreDraft({
    form: {
      template_id: template.id, subject_user_id: "fictional-adult-owner",
      facility_countersigner_user_id: "fictional-countersigner",
      boarding_effective_from: "2025-10-01", boarding_effective_through: "2026-12-31",
    },
    submission: null,
  }));

  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(screen.getByTestId("document-request-add-sheet")).toHaveTextContent(/paused/i));
  expect(api.post).not.toHaveBeenCalled();
  expect(mockCompleteDraft).not.toHaveBeenCalled();

  wireBoarding(true);
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await form.findByLabelText(/effective date/i)).toHaveValue("2025-10-01");
  expect(await form.findByLabelText(/end date/i)).toHaveValue("2026-12-31");
  await waitFor(() => expect(form.getByRole("button", { name: "Create request" })).toBeEnabled());
  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/document-signatures/requests", expect.objectContaining({
    boarding_term: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none" },
  }), expect.any(Object)));
});

test("changing the template keeps the dates until the manager clears both", async () => {
  const { form } = await openBoardingRequest(true);
  fireEvent.change(form.getByLabelText(/effective date/i), { target: { value: "2025-10-01" } });
  fireEvent.change(form.getByLabelText(/end date/i), { target: { value: "2026-12-31" } });
  fireEvent.change(form.getByLabelText("Template"), { target: { value: "fictional-waiver" } });
  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  expect(api.post).not.toHaveBeenCalled();
  expect(mockCompleteDraft).not.toHaveBeenCalled();
  fireEvent.change(form.getByLabelText(/effective date/i), { target: { value: "" } });
  fireEvent.change(form.getByLabelText(/end date/i), { target: { value: "" } });
  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [, submitted] = api.post.mock.calls[0];
  expect(submitted.template_id).toBe("fictional-waiver");
  expect(submitted).not.toHaveProperty("boarding_term");
});
