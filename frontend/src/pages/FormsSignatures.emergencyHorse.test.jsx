import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

// #1588: the emergency veterinary care authorization names the horse it is for; no other form does.
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  fmtDate: value => String(value || ""),
}));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "fictional-manager", barn_id: "fictional-barn", role: "barn_manager" } }),
}));
jest.mock("../hooks/useProtectedDraft", () => ({
  __esModule: true,
  default: () => ({
    status: "ready", ready: true, preserve: async () => true, update: async () => true,
    complete: async () => true, guardLocalLeave: action => action(),
  }),
}));
// The real Quick Add form, with a native select so the choices are deterministic in jsdom.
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

const VET = { id: "fictional-vet-template", display_name: "Fictional Emergency Vet Authorization",
  document_type: "emergency_vet_authorization", status: "active" };
const WAIVER = { id: "fictional-waiver", display_name: "Fictional Waiver",
  document_type: "general_liability_waiver", status: "active" };

beforeEach(() => jest.clearAllMocks());

function wire({ templates = [VET, WAIVER], horses = async () => ({ data: [
  { id: "fictional-horse-comet", name: "Comet" },
  { id: "fictional-horse-retired", name: "Retired", archived_at: "2026-11-01T00:00:00Z" },
] }) } = {}) {
  const reads = {
    "/document-signatures/document-types": { document_types: {} },
    "/document-signatures/templates": { templates },
    "/document-signatures/requests": { requests: [] },
    "/document-signatures/providers": {},
    "/document-signatures/docusign-send/mode": { mode: "sandbox", document_types: [] },
    "/feature-modules/forms-signatures": { records: [] },
  };
  api.get.mockImplementation(async path => (path === "/horses" ? horses() : { data: reads[path] }));
  api.post.mockResolvedValue({ data: { id: "fictional-request" } });
}

async function openRequest() {
  render(<FormsSignatures />);
  const open = screen.getByRole("button", { name: "Request" });
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  return within(screen.getByTestId("document-request-add-sheet"));
}

const horseReads = () => api.get.mock.calls.filter(([path]) => path === "/horses").length;

test("the emergency authorization asks for the horse and sends the one chosen", async () => {
  wire();
  const form = await openRequest();
  expect(form.queryByLabelText("Horse")).toBeNull();
  fireEvent.change(form.getByLabelText("Template"), { target: { value: VET.id } });
  const horse = form.getByLabelText("Horse");
  await waitFor(() => expect(within(horse).getByRole("option", { name: "Comet" })).toBeInTheDocument());
  // An archived horse is not offered.
  expect(within(horse).queryByRole("option", { name: "Retired" })).toBeNull();
  fireEvent.change(horse, { target: { value: "fictional-horse-comet" } });
  fireEvent.change(form.getByLabelText("Subject user ID"), { target: { value: "fictional-owner" } });
  fireEvent.click(form.getByRole("button", { name: "Create Request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [path, payload] = api.post.mock.calls[0];
  expect(path).toBe("/document-signatures/requests");
  expect(payload).toEqual(expect.objectContaining({
    template_id: VET.id, subject_user_id: "fictional-owner", authorization_horse_id: "fictional-horse-comet",
  }));
});

test("another form never sends a horse, even one chosen before the template changed", async () => {
  wire();
  const form = await openRequest();
  fireEvent.change(form.getByLabelText("Template"), { target: { value: VET.id } });
  const horse = form.getByLabelText("Horse");
  await waitFor(() => expect(within(horse).getByRole("option", { name: "Comet" })).toBeInTheDocument());
  fireEvent.change(horse, { target: { value: "fictional-horse-comet" } });
  fireEvent.change(form.getByLabelText("Template"), { target: { value: WAIVER.id } });
  expect(form.queryByLabelText("Horse")).toBeNull();
  fireEvent.change(form.getByLabelText("Subject user ID"), { target: { value: "fictional-owner" } });
  fireEvent.click(form.getByRole("button", { name: "Create Request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("authorization_horse_id");
});

test("horses are read only when the request sheet opens in a barn with the emergency form", async () => {
  wire({ templates: [WAIVER] });
  await openRequest();
  expect(horseReads()).toBe(0);
});

test("a failed horse read leaves the form usable and offers no horse", async () => {
  wire({ horses: async () => { throw new Error("offline"); } });
  const form = await openRequest();
  fireEvent.change(form.getByLabelText("Template"), { target: { value: VET.id } });
  await waitFor(() => expect(horseReads()).toBe(1));
  expect(within(form.getByLabelText("Horse")).getAllByRole("option").map(option => option.textContent)).toEqual(["Choose"]);
  expect(form.getByRole("button", { name: "Create Request" })).toBeEnabled();
});
