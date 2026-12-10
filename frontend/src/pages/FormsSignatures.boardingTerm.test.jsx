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
const mockSaveDraftOnClose = jest.fn();
jest.mock("../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: options => {
    if (options.enabled && options.adapter === "quick_add_document_request") {
      mockRestoreDraft = options.onRestore;
    }
    return {
      status: "ready", ready: true, preserve: async () => true, update: async () => true,
      complete: mockCompleteDraft,
      guardLocalLeave: action => {
        if (options.enabled && options.adapter === "quick_add_document_request") {
          mockSaveDraftOnClose({ ...options.value, form: { ...options.value.form } });
        }
        return action();
      },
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
    `/document-signatures/requests/${id}/docusign-send`, { boarding_confirmed_mode: "sandbox" },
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

test("an unconfirmed boarding send refreshes the choices before the manager retries", async () => {
  const id = "fictional-uncertain-boarding";
  const listPath = "/document-signatures/requests";
  const sendPath = `${listPath}/${id}/docusign-send`;
  const term = { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
    subject_name: "Fictional Adult Owner", countersigner_name: "Fictional First Manager" };
  const row = { id, display_name: "Fictional Boarding Agreement", document_type: "boarding_facility_services_agreement",
    status: "draft", minor_status: "adult", workflow_kind: "provider_signature",
    signer_roles: ["subject", "facility_countersigner"], boarding_offer: term };
  const recovered = { ...row, boarding_offer: { ...term, recovery: true,
    fresh_offer: { ...term, countersigner_name: "Fictional Renamed Manager" } } };
  wireBoarding(true, [row]);
  const initialRead = api.get.getMockImplementation();
  let state = "initial";
  let releaseRefresh;
  // The real screen makes the list requests. This mock transport supplies the
  // manager projection for each stage and holds the uncertainty refresh open.
  api.get.mockImplementation(path => {
    if (path !== listPath || state === "initial") return initialRead(path);
    if (state === "sent") return Promise.resolve({ data: { requests: [{ ...row, status: "sent" }] } });
    const reply = { data: { requests: [recovered], boarding_agreement_terms_enabled: true } };
    if (state === "refreshed") return Promise.resolve(reply);
    return new Promise(resolve => {
      releaseRefresh = () => {
        state = "refreshed";
        resolve(reply);
      };
    });
  });
  api.post.mockImplementationOnce(async () => {
    state = "uncertain";
    const detail = { code: "docusign_outcome_unknown",
      message: "DocuSign did not confirm the send. Try again in ten minutes to check for the earlier envelope." };
    throw Object.assign(new Error(detail.message), { response: { status: 502, data: { detail } } });
  }).mockImplementationOnce(async () => {
    state = "sent";
    return { data: { status: "sent", docusign_send: { state: "sent", mode: "sandbox" } } };
  });
  render(<FormsSignatures />);
  const label = { name: /Send for signature/ };
  fireEvent.click(await screen.findByRole("button", label));
  const original = screen.getByRole("group", label);
  expect(original).toHaveTextContent("Fictional First Manager countersigns");
  expect(original).not.toHaveTextContent("Fictional Renamed Manager");
  fireEvent.click(within(original).getByRole("button", { name: "Send now" }));

  await waitFor(() => expect(releaseRefresh).toEqual(expect.any(Function)));
  const pendingSend = screen.queryByRole("button", { name: "Send now" });
  if (pendingSend) expect(pendingSend).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenNthCalledWith(1, sendPath, { boarding_confirmed_mode: "sandbox" });

  await act(async () => { releaseRefresh(); });
  if (!screen.queryByRole("group", label)) {
    fireEvent.click(await screen.findByRole("button", label));
  }
  const retry = await screen.findByRole("group", label);
  await waitFor(() => {
    expect(retry).toHaveTextContent(/earlier attempt.*Fictional First Manager countersigns/i);
    expect(retry).toHaveTextContent(/if a new send is needed.*Fictional Renamed Manager countersigns/i);
  });
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(within(retry).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post).toHaveBeenNthCalledWith(2, sendPath, { boarding_confirmed_mode: "sandbox" });
});

test("an unavailable boarding refresh keeps the old confirmation closed until the request is read again", async () => {
  const row = { id: "fictional-refresh-boarding", display_name: "Fictional Boarding Agreement",
    status: "draft", minor_status: "adult", workflow_kind: "provider_signature",
    document_type: "boarding_facility_services_agreement",
    boarding_offer: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
      subject_name: "Fictional Owner", countersigner_name: "Fictional Manager" } };
  wireBoarding(true, [row]);
  render(<FormsSignatures />);
  const send = { name: /Send for signature/ };
  fireEvent.click(await screen.findByRole("button", send));
  const read = api.get.getMockImplementation();
  api.get.mockImplementation(path => path === "/document-signatures/requests"
    ? Promise.reject(new Error("Fictional request list unavailable")) : read(path));
  api.post.mockRejectedValueOnce(new Error("Fictional send response unavailable"));
  fireEvent.click(screen.getByRole("button", { name: "Send now" }));

  await screen.findByText(/these lists couldn't be refreshed/i);
  expect(screen.getByRole("button", send)).toBeDisabled();
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  wireBoarding(true, [{ ...row, status: "sent" }]);
  fireEvent.click(screen.getByTestId("forms-refresh"));
  await waitFor(() => expect(screen.queryByRole("button", send)).toBeNull());
  expect(document.getElementById(`document-request-${row.id}`)).toHaveTextContent("sent");
  expect(api.post).toHaveBeenCalledTimes(1);
});

function boardingSendRow(id, offer = {}) {
  return {
    id, display_name: "Fictional Boarding Agreement", document_type: "boarding_facility_services_agreement",
    status: "draft", minor_status: "adult", workflow_kind: "provider_signature",
    signer_roles: ["subject", "facility_countersigner"],
    boarding_offer: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
      subject_name: "Fictional Adult Owner", countersigner_name: "Fictional First Manager", ...offer },
  };
}

test("paused boarding shows a check-only action and asks before a fresh send", async () => {
  const row = boardingSendRow("fictional-check-only", { recovery: true, fresh_offer: null });
  const freshOffer = boardingSendRow(row.id, { countersigner_name: "Fictional Current Manager" }).boarding_offer;
  const resumed = { ...row, boarding_offer: { ...row.boarding_offer, fresh_offer: freshOffer } };
  const listPath = "/document-signatures/requests";
  const sendPath = `${listPath}/${row.id}/docusign-send`;
  wireBoarding(false, [row]);
  render(<FormsSignatures />);
  const opener = { name: /send for signature|check.*earlier|check.*docusign/i };
  fireEvent.click(await screen.findByRole("button", opener));
  const paused = within(document.getElementById(`document-request-${row.id}`)).getByRole("group");
  expect(paused).toHaveTextContent(/new fixed.term sends are paused/i);
  expect(paused).toHaveTextContent("Fictional First Manager");
  const check = within(paused).getByRole("button", { name: /check/i });
  expect(within(paused).queryByRole("button", { name: "Send now" })).toBeNull();

  api.post.mockImplementationOnce(async () => {
    wireBoarding(true, [resumed]);
    const detail = { code: "boarding_reconfirm_required",
      message: "No recoverable envelope was found." };
    throw Object.assign(new Error(detail.message), { response: { status: 409, data: { detail } } });
  });
  fireEvent.click(check);
  await waitFor(() => expect(api.post).toHaveBeenNthCalledWith(1, sendPath, { boarding_recovery_only: true }));

  const send = { name: /Send for signature/ };
  fireEvent.click(await screen.findByRole("button", send));
  const fresh = screen.getByRole("group", send);
  expect(fresh).toHaveTextContent("Fictional Adult Owner");
  expect(fresh).toHaveTextContent(/earlier attempt.*Fictional First Manager/i);
  expect(fresh).toHaveTextContent(/if a new send is needed.*Fictional Current Manager/i);
  expect(fresh).toHaveTextContent("2025-10-01");
  expect(fresh).toHaveTextContent("2026-12-31");
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(within(fresh).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenNthCalledWith(2, sendPath, { boarding_confirmed_mode: "sandbox" }));
});

test("a boarding account-change refusal reloads this request before another deliberate send", async () => {
  const row = boardingSendRow("fictional-account-change");
  const recovered = boardingSendRow(row.id, { recovery: true, countersigner_name: "Fictional Earlier Manager",
    fresh_offer: { ...row.boarding_offer, countersigner_name: "Fictional Current Manager" } });
  const listPath = "/document-signatures/requests";
  const sendPath = `${listPath}/${row.id}/docusign-send`;
  wireBoarding(true, [row]);
  render(<FormsSignatures />);
  const send = { name: /Send for signature/ };
  fireEvent.click(await screen.findByRole("button", send));
  const original = screen.getByRole("group", send);
  expect(original).toHaveTextContent("Fictional First Manager");
  const readsBefore = api.get.mock.calls.filter(([path]) => path === listPath).length;

  api.post.mockImplementationOnce(async () => {
    wireBoarding(true, [recovered]);
    const detail = { code: "boarding_attempt_account_changed",
      message: "The earlier boarding envelope must be checked in its original account." };
    throw Object.assign(new Error(detail.message), { response: { status: 409, data: { detail } } });
  });
  fireEvent.click(within(original).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.get.mock.calls.filter(([path]) => path === listPath)).toHaveLength(readsBefore + 1));
  await screen.findByText(/must be checked in its original account/i);
  expect(screen.queryByRole("group", send)).toBeNull();
  await waitFor(() => expect(screen.getByRole("button", send)).toBeEnabled());
  fireEvent.click(screen.getByRole("button", send));
  const retry = screen.getByRole("group", send);
  expect(retry).toHaveTextContent(/earlier attempt.*Fictional Earlier Manager countersigns/i);
  expect(retry).toHaveTextContent(/if a new send is needed.*Fictional Current Manager countersigns/i);
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(within(retry).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenNthCalledWith(2, sendPath, { boarding_confirmed_mode: "sandbox" }));
});

test("a provider-created boarding row offers no initial Send beside an unissued draft", async () => {
  const draft = boardingSendRow("fictional-unissued");
  const attached = { ...boardingSendRow("fictional-attached"), docusign_envelope_attached: true };
  wireBoarding(true, [attached, draft]);
  render(<FormsSignatures />);
  const send = { name: /Send for signature/ };
  const request = row => within(document.getElementById(`document-request-${row.id}`));
  await waitFor(() => expect(request(draft).getByRole("button", send)).toBeEnabled());
  expect(request(attached).getByText("draft")).toBeInTheDocument();
  expect(request(attached).queryByRole("button", send)).toBeNull();
});

test("refreshing an open boarding check requires the manager to reopen the current plan", async () => {
  const row = boardingSendRow("fictional-refresh-plan", { recovery: true, fresh_offer: null });
  wireBoarding(false, [row]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", { name: /check earlier envelope/i }));
  expect(screen.getByRole("group", { name: /check earlier envelope/i })).toHaveTextContent(/new fixed.term sends are paused/i);

  const read = api.get.getMockImplementation();
  api.get.mockImplementation(path => path === "/document-signatures/requests"
    ? Promise.reject(new Error("Fictional list unavailable")) : read(path));
  fireEvent.click(screen.getByTestId("forms-refresh"));
  await screen.findByText(/these lists couldn't be refreshed/i);
  expect(screen.queryByRole("group", { name: /check earlier envelope/i })).toBeNull();
  expect(screen.getByRole("button", { name: /check earlier envelope/i })).toBeDisabled();

  const fresh = boardingSendRow(row.id, { countersigner_name: "Fictional Current Manager" });
  wireBoarding(false, [fresh]);
  fireEvent.click(screen.getByTestId("forms-refresh"));
  await waitFor(() => expect(screen.queryByTestId(`docusign-send-${row.id}`)).toBeNull());
  wireBoarding(true, [fresh]);
  fireEvent.click(screen.getByTestId("forms-refresh"));
  const opener = await screen.findByRole("button", { name: /Send for signature/ });
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  fireEvent.click(opener);
  expect(screen.getByRole("group", { name: /Send for signature/ })).toHaveTextContent("Fictional Current Manager");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["live", "sandbox"])("boarding refresh asks for current recipients and confirms %s", async mode => {
  const row = boardingSendRow("fictional-mode-refresh");
  const refreshed = boardingSendRow(row.id, { countersigner_name: "Fictional Current Manager" });
  const listPath = "/document-signatures/requests";
  const modePath = "/document-signatures/docusign-send/mode";
  const sendPath = `${listPath}/${row.id}/docusign-send`;
  const send = { name: /Send for signature/ };
  wireBoarding(true, [row]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", send));
  expect(screen.getByRole("group", send)).toHaveTextContent("Fictional First Manager");
  expect(screen.getByRole("group", send)).toHaveTextContent(/emails go to the test inbox/i);
  expect(api.post).not.toHaveBeenCalled();

  wireBoarding(true, [refreshed]);
  const read = api.get.getMockImplementation();
  let releaseMode;
  api.get.mockImplementation(path => path === modePath
    ? new Promise(resolve => {
      releaseMode = () => resolve({ data: { mode, document_types: [row.document_type] } });
    })
    : read(path));
  fireEvent.click(screen.getByTestId("forms-refresh"));
  await waitFor(() => expect(releaseMode).toEqual(expect.any(Function)));
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  const pending = screen.queryByRole("button", send);
  if (pending) expect(pending).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();

  await act(async () => { releaseMode(); });
  await waitFor(() => expect(screen.getByRole("button", send)).toBeEnabled());
  fireEvent.click(screen.getByRole("button", send));
  const panel = screen.getByRole("group", send);
  expect(panel).toHaveTextContent("Fictional Adult Owner");
  expect(panel).toHaveTextContent("Fictional Current Manager");
  expect(panel).toHaveTextContent("2025-10-01");
  expect(panel).toHaveTextContent("2026-12-31");
  if (mode === "sandbox") {
    expect(panel).toHaveTextContent(/emails go to the test inbox/i);
  } else {
    expect(panel).not.toHaveTextContent(/test inbox/i);
    expect(panel).toHaveTextContent(/emails? (?:each|both|the) (?:named )?signers?|emails? .*people named/i);
  }
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(within(panel).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(sendPath, { boarding_confirmed_mode: mode }));
});

test("an older mode reply cannot reopen boarding after the current mode read fails", async () => {
  const row = boardingSendRow("fictional-mode-refusal");
  const send = { name: /Send for signature/ };
  const modePath = "/document-signatures/docusign-send/mode";
  wireBoarding(true, [row]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", send));

  const read = api.get.getMockImplementation();
  let finishOlderRead;
  api.get.mockImplementation(path => path === modePath
    ? new Promise(resolve => { finishOlderRead = () => resolve({ data: {
      mode: "sandbox", document_types: [row.document_type],
    } }); })
    : read(path));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "boarding_mode_changed", message: "Review the current delivery mode and recipients before sending.",
  } } } });
  fireEvent.click(screen.getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(finishOlderRead).toEqual(expect.any(Function)));
  expect(screen.queryByRole("group", send)).toBeNull();

  api.get.mockImplementation(path => path === modePath ? Promise.reject(new Error("Fictional mode unavailable")) : read(path));
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.queryByRole("button", send)).toBeNull();
  await act(async () => { finishOlderRead(); });
  expect(document.getElementById(`document-request-${row.id}`)).toHaveTextContent(row.display_name);
  expect(screen.queryByRole("button", send)).toBeNull();
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a recovered dated request stays intact while new fixed terms are paused", async () => {
  const { form, template } = await openBoardingRequest(false);
  const originalDraft = {
    form: {
      template_id: template.id, subject_user_id: "fictional-adult-owner",
      facility_countersigner_user_id: "fictional-countersigner",
      boarding_effective_from: "2025-10-01", boarding_effective_through: "2026-12-31",
    },
    submission: null,
  };
  act(() => mockRestoreDraft(originalDraft));

  fireEvent.click(form.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(screen.getByTestId("document-request-add-sheet")).toHaveTextContent(/paused/i));
  expect(api.post).not.toHaveBeenCalled();
  expect(mockCompleteDraft).not.toHaveBeenCalled();
  expect(form.getByLabelText(/effective date/i)).toHaveValue("2025-10-01");
  expect(form.getByLabelText(/end date/i)).toHaveValue("2026-12-31");

  expect(screen.queryByRole("button", { name: "Refresh" })).not.toBeInTheDocument();
  fireEvent.click(form.getByRole("button", { name: "Close" }));
  await screen.findByRole("button", { name: "Refresh" });
  expect(mockSaveDraftOnClose).toHaveBeenCalledTimes(1);
  const [draftSavedOnClose] = mockSaveDraftOnClose.mock.calls[0];
  expect(draftSavedOnClose).toEqual(originalDraft);
  expect(screen.queryByRole("dialog", { name: "Create document request" })).not.toBeInTheDocument();

  wireBoarding(true);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refresh" })); });
  fireEvent.click(screen.getByRole("button", { name: "Request" }));
  const reopened = within(await screen.findByRole("dialog", { name: "Create document request" }));
  act(() => mockRestoreDraft(draftSavedOnClose));
  expect(await reopened.findByLabelText(/effective date/i)).toHaveValue("2025-10-01");
  expect(await reopened.findByLabelText(/end date/i)).toHaveValue("2026-12-31");
  await waitFor(() => expect(reopened.getByRole("button", { name: "Create request" })).toBeEnabled());
  fireEvent.click(reopened.getByRole("button", { name: "Create request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/document-signatures/requests", expect.objectContaining({
    boarding_term: { effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none" },
  }), expect.any(Object)));
  expect(api.post).toHaveBeenCalledTimes(1);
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


test("Forms setup and lists remain available while the boarding mode read is pending", async () => {
  const row = boardingSendRow("fictional-delayed-mode");
  const modePath = "/document-signatures/docusign-send/mode";
  const formsPath = "/feature-modules/forms-signatures";
  const send = { name: /Send for signature/ };
  const template = wireBoarding(true, [row]);
  const read = api.get.getMockImplementation();
  let finishMode;
  api.get.mockImplementation(path => {
    if (path === modePath) {
      return new Promise(resolve => { finishMode = resolve; });
    }
    if (path === formsPath) {
      return Promise.resolve({ data: { records: [{
        id: "fictional-local-form", data: { form_name: "Fictional local acknowledgement" },
      }] } });
    }
    return read(path);
  });
  await act(async () => { render(<FormsSignatures />); });

  expect(finishMode).toEqual(expect.any(Function));
  expect(screen.getByTestId("document-request-add")).toBeEnabled();
  expect(within(screen.getByTestId("document-workflow-foundation")).getAllByText(template.display_name)).toHaveLength(2);
  expect(document.getElementById(`document-request-${row.id}`)).toBeVisible();
  expect(screen.getByText("Fictional local acknowledgement")).toBeVisible();
  const pendingSend = screen.queryByRole("button", send);
  if (pendingSend) expect(pendingSend).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();

  await act(async () => { finishMode({ data: { mode: "sandbox", document_types: [row.document_type] } }); });
  fireEvent.click(await screen.findByRole("button", send));
  const panel = screen.getByRole("group", send);
  expect(panel).toHaveTextContent("Fictional First Manager countersigns");
  expect(panel).toHaveTextContent(/emails go to the test inbox/i);
});


test("an enabled boarding recovery lets the manager check the earlier offer separately from Send", async () => {
  const row = boardingSendRow("fictional-select-check");
  const freshOffer = { ...row.boarding_offer, countersigner_name: "Fictional Current Manager" };
  const uncertain = { ...row, boarding_offer: { ...row.boarding_offer, recovery: true, fresh_offer: freshOffer } };
  const check = { name: /check earlier envelope/i };
  const send = { name: /send for signature/i };
  const sendPath = `/document-signatures/requests/${row.id}/docusign-send`;
  wireBoarding(true, [uncertain]);
  render(<FormsSignatures />);
  expect(await screen.findByRole("button", send)).toBeEnabled();
  fireEvent.click(await screen.findByRole("button", check));
  const checking = screen.getByRole("group", check);
  expect(checking).toHaveTextContent("Fictional First Manager countersigns");
  expect(checking).toHaveTextContent("2025-10-01");
  expect(checking).toHaveTextContent("2026-12-31");
  expect(checking).not.toHaveTextContent(/paused|Fictional Current Manager|test inbox/i);
  expect(within(checking).queryByRole("button", { name: "Send now" })).toBeNull();

  let rejectCheck;
  api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectCheck = reject; }));
  fireEvent.click(within(checking).getByRole("button", check));
  expect(api.post).toHaveBeenNthCalledWith(1, sendPath, { boarding_recovery_only: true });

  const afterRefresh = { ...uncertain, boarding_offer: { ...uncertain.boarding_offer,
    fresh_offer: { ...freshOffer, countersigner_name: "Fictional Refreshed Manager" } } };
  wireBoarding(true, [afterRefresh]);
  await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); });
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  const pendingSend = screen.queryByRole("button", send);
  if (pendingSend) expect(pendingSend).toBeDisabled();

  await act(async () => {
    rejectCheck({ response: { status: 409, data: { detail: {
      code: "boarding_reconfirm_required", message: "No recoverable envelope was found.",
    } } } });
  });
  await waitFor(() => expect(screen.getByRole("button", send)).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", send));
  const panel = screen.getByRole("group", send);
  expect(panel).toHaveTextContent(/earlier attempt.*Fictional First Manager/i);
  expect(panel).toHaveTextContent(/if a new send is needed.*Fictional Refreshed Manager/i);
  fireEvent.click(within(panel).getByRole("button", { name: "Send now" }));
  await waitFor(() => expect(api.post).toHaveBeenNthCalledWith(2, sendPath, { boarding_confirmed_mode: "sandbox" }));
});


test.each(["enabled", "paused"])("boarding Check reports only the lookup result and refreshes %s actions", async state => {
  const enabled = state === "enabled";
  const row = boardingSendRow("fictional-check-result");
  const fresh = { ...row.boarding_offer, countersigner_name: "Fictional Current Manager" };
  const earlier = { ...row, boarding_offer: { ...row.boarding_offer, recovery: true, fresh_offer: enabled ? fresh : null } };
  const listPath = "/document-signatures/requests";
  const check = { name: /check earlier envelope/i };
  const send = { name: /send for signature/i };
  const message = "No recoverable envelope was found.";
  const { toast } = jest.requireMock("sonner");
  wireBoarding(enabled, [earlier]);
  render(<FormsSignatures />);
  fireEvent.click(await screen.findByRole("button", check));
  const panel = screen.getByRole("group", check);
  expect(panel).toHaveTextContent("Fictional First Manager");
  expect(panel).not.toHaveTextContent("Fictional Current Manager");

  api.get.mockClear();
  api.post.mockRejectedValueOnce({
    response: { status: 409, data: { detail: { code: "boarding_reconfirm_required", message } } },
  });
  fireEvent.click(within(panel).getByRole("button", check));

  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(message));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${listPath}/${row.id}/docusign-send`, { boarding_recovery_only: true });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(listPath));
  await waitFor(() => expect(screen.getByRole("button", check)).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Send now" })).toBeNull();
  if (enabled) {
    expect(screen.getByRole("button", send)).toBeEnabled();
  } else {
    expect(screen.queryByRole("button", send)).toBeNull();
  }
});
