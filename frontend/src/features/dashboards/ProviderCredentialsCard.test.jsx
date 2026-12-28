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
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;   // stable across renders, as the real hook's is
jest.mock("../../hooks/useOperationalRecovery", () => ({
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }),
}));

const row = (over = {}) => ({
  id: "cred-1", kind: "farrier_certification", credential_label: "Certified Journeyman Farrier", issuer: "AFA",
  jurisdiction: "KY", license_number: "F-1", status: "pending_review", effective_status: "pending", expires_at: null,
  restrictions: [], verification: null, history: [], ...over,
});
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true;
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

test("a failed first load shows nothing: it says nothing about the switch", async () => {
  for (const failure of [{ response: { status: 500 } }, { response: { status: 429 } }, new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = render(<ProviderCredentialsCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("a reload that fails after a good load says so, and keeps the list", async () => {
  api.get.mockResolvedValue({ data: { items: [row()] } });
  api.post.mockResolvedValue({ data: row({ status: "withdrawn", effective_status: "withdrawn" }) });
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-withdraw-cred-1"));
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  expect(await screen.findByTestId("provider-credentials-failed")).toBeInTheDocument();
  expect(screen.getByTestId("provider-credential-cred-1")).toBeInTheDocument();
});

test("a reply for someone who has since changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  const { container } = render(<ProviderCredentialsCard />);
  mockCurrent = false;
  answer({ data: { items: [row()] } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(container).toBeEmptyDOMElement();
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

test("sends the expiry date when one is given", async () => {
  api.post.mockResolvedValue({ data: row() });
  render(<ProviderCredentialsCard />);
  await screen.findByTestId("provider-credentials-empty");
  fill("Name of the credential", "Equine DVM");
  fill("Licensing authority", "Kentucky Board");
  fill("State or jurisdiction", "KY");
  fill("License or certificate number", "12345");
  fill("Expiry date (optional)", "2027-06-30");
  fireEvent.click(screen.getByTestId("provider-credential-submit"));
  await waitFor(() => expect(api.post.mock.calls[0][1].claimed_expires_at).toBe("2027-06-30"));
});

test("a transport failure never shows its raw message", async () => {
  api.post.mockRejectedValue(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: {} } }));
  render(<ProviderCredentialsCard />);
  await screen.findByTestId("provider-credentials-empty");
  fill("Name of the credential", "Equine DVM");
  fill("Licensing authority", "Kentucky Board");
  fill("State or jurisdiction", "KY");
  fill("License or certificate number", "12345");
  fireEvent.click(screen.getByTestId("provider-credential-submit"));
  const notice = await screen.findByTestId("provider-credential-notice");
  expect(notice).toHaveTextContent("could not be sent");
  expect(notice).not.toHaveTextContent("status code");
});

test("a credential that ended badly shows the reviewer's reason", async () => {
  api.get.mockResolvedValue({ data: { items: [
    row({ status: "rejected", effective_status: "rejected", history: [{ event: "claimed", reason: null }, { event: "reject", reason: "No such license" }] }),
    row({ id: "cred-2", status: "verified", effective_status: "verified", history: [{ event: "verify", reason: "internal" }] }),
  ] } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-cred-1")).toHaveTextContent("Reason: No such license");
  expect(screen.getByTestId("provider-credential-cred-2")).not.toHaveTextContent("Reason:");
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

test("withdraw calls the route and reloads", async () => {
  api.get.mockResolvedValue({ data: { items: [row()] } });
  api.post.mockResolvedValueOnce({ data: row({ status: "withdrawn", effective_status: "withdrawn" }) });
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-withdraw-cred-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/service-provider/credentials/cred-1/withdraw", {}, mockConfig));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a double tap sends one withdrawal, and a stale one reloads in plain words", async () => {
  api.get.mockResolvedValue({ data: { items: [row()] } });
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  render(<ProviderCredentialsCard />);
  const button = await screen.findByTestId("provider-credential-withdraw-cred-1");
  fireEvent.click(button);
  fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: row() });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByTestId("provider-credential-withdraw-cred-1")).toBeEnabled());
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This credential is verified_restricted; it stays on record." } } });
  fireEvent.click(screen.getByTestId("provider-credential-withdraw-cred-1"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This credential has changed. Here's where it stands now."));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
});

test("a pending claim says since when it has waited; a decided one doesn't (Q24-2)", async () => {
  api.get.mockResolvedValue({ data: { items: [
    row({ created_at: "2026-11-09T15:00:00+00:00" }),
    row({ id: "cred-2", status: "verified", effective_status: "verified", created_at: "2026-10-01T15:00:00+00:00" }),
  ], summary: { credentials: [], on_record: true, adverse: false } } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-waiting-cred-1")).toHaveTextContent(
    "Waiting for review since date:2026-11-09T15:00:00+00:00");
  expect(screen.queryByTestId("provider-credential-waiting-cred-2")).toBeNull();
});

// Q24-3: one answer to a decline (decline_state comes from GET /service-provider/credentials).
const declined = (over = {}) => row({
  status: "rejected", effective_status: "rejected", decline_state: "answerable",
  history: [{ event: "claimed" }, { event: "reject", reason: "No match on the register" }], ...over,
});

test("a declined claim says it can be answered once, and sends the answer", async () => {
  api.get.mockResolvedValue({ data: { items: [declined()] } });
  api.post.mockResolvedValue({ data: {} });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-answerable-cred-1")).toHaveTextContent("Declined. You can answer this once with new evidence.");
  expect(screen.queryByTestId("provider-credential-answer-form-cred-1")).toBeNull();
  fireEvent.click(screen.getByTestId("provider-credential-answer-open-cred-1"));
  const send = screen.getByTestId("provider-credential-answer-send-cred-1");
  expect(send).toBeDisabled();
  fill("What is the new evidence?", "  The board reissued it under my married name.  ");
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(
    "/service-provider/credentials/cred-1/answer",
    { evidence: "The board reissued it under my married name.", source: null }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Your answer was sent. A different reviewer decides it."));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("an answered claim waits with its answer named, and can't be withdrawn", async () => {
  api.get.mockResolvedValue({ data: { items: [row({
    decline_state: "answered", waiting_since: "2026-11-20T10:00:00+00:00",
    history: [{ event: "claimed" }, { event: "reject" }, { event: "answered" }],
  })] } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-waiting-cred-1")).toHaveTextContent("Waiting for review since date:2026-11-20T10:00:00+00:00 (your answer)");
  expect(screen.queryByTestId("provider-credential-withdraw-cred-1")).toBeNull();
});

test("a reopened claim that was answered before still can't be withdrawn", async () => {
  api.get.mockResolvedValue({ data: { items: [row({
    decline_state: null, waiting_since: "2026-11-21T10:00:00+00:00",
    history: [{ event: "claimed" }, { event: "reject" }, { event: "answered" }, { event: "reject" }, { event: "reopened" }],
  })] } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-waiting-cred-1")).not.toHaveTextContent("(your answer)");
  expect(screen.queryByTestId("provider-credential-withdraw-cred-1")).toBeNull();
});

test("a final decline says so and offers no answer", async () => {
  api.get.mockResolvedValue({ data: { items: [declined({ decline_state: "final" })] } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-final-cred-1")).toHaveTextContent("Declined after your answer. This decision is final.");
  expect(screen.queryByTestId("provider-credential-answerable-cred-1")).toBeNull();
  expect(screen.queryByTestId("provider-credential-answer-open-cred-1")).toBeNull();
});

test("a refused answer shows the server's words and what is true now", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [declined()] } });
  api.get.mockResolvedValue({ data: { items: [declined({ decline_state: "final" })] } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "You have already answered the decline of this credential." } } });
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-answer-open-cred-1"));
  fill("What is the new evidence?", "New evidence");
  fireEvent.click(screen.getByTestId("provider-credential-answer-send-cred-1"));
  expect(await screen.findByTestId("provider-credential-answer-notice")).toHaveTextContent("You have already answered the decline of this credential.");
  expect(await screen.findByTestId("provider-credential-final-cred-1")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-credential-answer-form-cred-1")).toBeNull();
});

test("while an answer is sending, Cancel and the other rows' answer buttons do nothing", async () => {
  api.get.mockResolvedValue({ data: { items: [declined(), declined({ id: "cred-2" })] } });
  let finish;
  api.post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-answer-open-cred-1"));
  fill("What is the new evidence?", "New evidence");
  fireEvent.click(screen.getByTestId("provider-credential-answer-send-cred-1"));
  await waitFor(() => expect(screen.getByTestId("provider-credential-answer-send-cred-1")).toHaveTextContent("Sending..."));
  expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
  // What was sent is what counts: neither field can be changed while it is on its way.
  expect(screen.getByLabelText("What is the new evidence?")).toBeDisabled();
  expect(screen.getByLabelText("Where a reviewer can check it (optional)")).toBeDisabled();
  expect(screen.getByTestId("provider-credential-answer-open-cred-2")).toBeDisabled();
  fireEvent.click(screen.getByTestId("provider-credential-answer-open-cred-2"));
  expect(screen.queryByTestId("provider-credential-answer-form-cred-2")).toBeNull();
  expect(screen.getByTestId("provider-credential-answer-form-cred-1")).toBeInTheDocument();
  finish({ data: {} });
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
});

test("a refusal that leaves the claim answerable keeps what was typed, so it can be sent again", async () => {
  api.get.mockResolvedValue({ data: { items: [declined()] } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The credential changed. Reload it and try again." } } });
  api.post.mockResolvedValue({ data: {} });
  render(<ProviderCredentialsCard />);
  fireEvent.click(await screen.findByTestId("provider-credential-answer-open-cred-1"));
  fill("What is the new evidence?", "New evidence");
  fireEvent.click(screen.getByTestId("provider-credential-answer-send-cred-1"));
  expect(await screen.findByTestId("provider-credential-answer-notice")).toHaveTextContent("The credential changed. Reload it and try again.");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("What is the new evidence?")).toHaveValue("New evidence");
  fireEvent.click(screen.getByTestId("provider-credential-answer-send-cred-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
});


// FF-02-R003 (a): a claim the provider's sign-up made names no licensing authority, and the card says so.
test("a claim made at sign-up says its licensing authority was not given", async () => {
  api.get.mockResolvedValue({ data: { items: [row({ issuer: null, source: "signup", kind: "veterinary_license" })],
                                      summary: { credentials: [], on_record: true, adverse: false } } });
  render(<ProviderCredentialsCard />);
  expect(await screen.findByTestId("provider-credential-cred-1")).toHaveTextContent("Not given at sign-up · KY");
});

test("a claim the provider made names its licensing authority, as before", async () => {
  api.get.mockResolvedValue({ data: { items: [row()], summary: { credentials: [], on_record: true, adverse: false } } });
  render(<ProviderCredentialsCard />);
  const card = await screen.findByTestId("provider-credential-cred-1");
  expect(card).toHaveTextContent("AFA · KY");
  expect(card).not.toHaveTextContent("Not given at sign-up");
});
