// FF-27-R002: the provider's credentials card, against the shapes
// GET/POST /service-provider/credentials return (core.provider_credentials.owner_view).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderCredentialsCard from "./ProviderCredentialsCard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
  operationError: (error, fallback) => error?.response?.data?.detail || fallback,
}));

const row = (over = {}) => ({
  id: "cred-1", kind: "farrier_certification", credential_label: "Certified Journeyman Farrier", issuer: "AFA",
  jurisdiction: "KY", license_number: "F-1", status: "pending_review", effective_status: "pending", expires_at: null,
  restrictions: [], verification: null, history: [], ...over,
});
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { items: [], summary: { credentials: [], on_record: false, adverse: false } } });
});

test("stays away while the switch is off or the reader is not a provider", async () => {
  for (const status of [404, 403]) {
    api.get.mockRejectedValueOnce({ response: { status } });
    const { container, unmount } = render(<ProviderCredentialsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    unmount();
  }
});

test("a server failure says so instead of looking like an empty list", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credentials-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-credentials-empty")).toBeNull();
});

test("shows each credential's effective status, expiry and restrictions; only a pending one can be withdrawn", async () => {
  api.get.mockResolvedValue({ data: { items: [
    row(),
    row({ id: "cred-2", status: "verified", effective_status: "verified_restricted", expires_at: "2027-06-30T23:59:59+00:00", restrictions: ["Equine only"] }),
    row({ id: "cred-3", status: "verified", effective_status: "expired" }),
  ] } });
  render(<ProviderCredentialsCard />);
  const pending = await screen.findByTestId("provider-credential-cred-1");
  expect(pending).toHaveTextContent("Waiting for review");
  expect(pending).toHaveTextContent("Farrier certification · AFA · KY");
  const restricted = screen.getByTestId("provider-credential-cred-2");
  expect(restricted).toHaveTextContent("Verified, with restrictions");
  expect(restricted).toHaveTextContent("date:2027-06-30T23:59:59+00:00");
  expect(restricted).toHaveTextContent("Equine only");
  expect(screen.getByTestId("provider-credential-cred-3")).toHaveTextContent("Expired");
  expect(screen.getByTestId("provider-credential-withdraw-cred-1")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-credential-withdraw-cred-2")).toBeNull();
  expect(screen.queryByTestId("provider-credential-withdraw-cred-3")).toBeNull();
});

test("sends the claim the route takes, trimmed, then reloads and clears the form", async () => {
  api.post.mockResolvedValue({ data: row() });
  render(<ProviderCredentialsCard />);
  await screen.findByTestId("provider-credentials-empty");
  expect(screen.getByTestId("provider-credential-submit")).toBeDisabled();
  fill("Type", "veterinary_license");
  fill("Name of the credential", " Equine DVM ");
  fill("Licensing authority", " Kentucky Board ");
  fill("State or jurisdiction", " KY ");
  fill("License or certificate number", " 12345 ");
  fireEvent.click(screen.getByTestId("provider-credential-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/credentials", {
    kind: "veterinary_license", credential_label: "Equine DVM", issuer: "Kentucky Board", jurisdiction: "KY",
    license_number: "12345", claimed_expires_at: null,
  }, mockConfig));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Name of the credential")).toHaveValue("");
  expect(toast.success).toHaveBeenCalled();
});

test("a refused claim shows the server's reason and keeps what was typed", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You already have this credential on record." } } });
  render(<ProviderCredentialsCard />);
  await screen.findByTestId("provider-credentials-empty");
  fill("Name of the credential", "Equine DVM");
  fill("Licensing authority", "Kentucky Board");
  fill("State or jurisdiction", "KY");
  fill("License or certificate number", "12345");
  fireEvent.click(screen.getByTestId("provider-credential-submit"));
  expect(await screen.findByTestId("provider-credential-notice")).toHaveTextContent("already have this credential");
  expect(screen.getByLabelText("License or certificate number")).toHaveValue("12345");
});

test("withdraw calls the route and reloads; a refusal is shown", async () => {
  api.get.mockResolvedValue({ data: { items: [row()] } });
  api.post.mockResolvedValueOnce({ data: row({ status: "withdrawn", effective_status: "withdrawn" }) });
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-withdraw-cred-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/credentials/cred-1/withdraw", {}, mockConfig));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This credential is verified; it stays on record." } } });
  fireEvent.click(screen.getByTestId("provider-credential-withdraw-cred-1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This credential is verified; it stays on record."));
});
