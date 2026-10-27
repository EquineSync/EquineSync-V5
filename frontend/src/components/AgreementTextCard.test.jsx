// FF-30-R012: stored agreement text versions, and an explanation that cites one and is a review aid, not legal advice.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import AgreementTextCard, { LABEL } from "./AgreementTextCard";

const template = { id: "t-1", display_name: "General liability waiver" };
const v1 = { id: "agr_txt_1", version: 1, sha256: "a".repeat(64), hash_verified: true };
const history = { template_id: "t-1", versions: [v1], latest_version: 1, failing_version_ids: [] };
const explanation = {
  label: LABEL, review_aid: true, legal_advice: false, job: { status: "draft_ready" },
  cites: { version_id: "agr_txt_1", version: 1, sha256: "a".repeat(64), hash_verified: true },
  explanation: { points: [{ text: "You must wear a helmet.", paragraph_ids: ["p2"], quotes: [{ id: "p2", text: "Wear a helmet at all times." }],
    unclear: ["Does this include groundwork?"] }], dropped_uncited_points: 2 },
};

beforeEach(() => jest.resetAllMocks());

const openCard = async () => {
  fireEvent.click(await screen.findByTestId("agreement-text-toggle"));
};

test("renders nothing when the switch is off", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<AgreementTextCard template={template} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/document-signatures/templates/t-1/texts"));
  expect(container).toBeEmptyDOMElement();
});

test("the explanation is labelled a review aid, cites the stored version and quotes its paragraphs", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? explanation : history }));
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  const card = await screen.findByTestId("agreement-explanation");
  expect(screen.getByTestId("agreement-explanation-label")).toHaveTextContent("A review aid, not legal advice");
  expect(card).toHaveTextContent("Explains stored version 1 (aaaaaaaaaaaa, id agr_txt_1)");
  expect(card).toHaveTextContent("p2: Wear a helmet at all times.");
  expect(card).toHaveTextContent("2 point(s) left out");
  expect(api.post).toHaveBeenCalledWith("/ai/agreement-explanations/prepare",
    expect.objectContaining({ version_id: "agr_txt_1", sha256: "a".repeat(64) }));
});

test("a refused explanation shows the server's reason and no points", async () => {
  api.get.mockResolvedValue({ data: history });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { message: "This stored agreement text does not match its recorded hash, so it is not explained." } } } });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  expect(await screen.findByTestId("agreement-text-message")).toHaveTextContent("does not match its recorded hash");
  expect(screen.queryByTestId("agreement-explanation")).toBeNull();
});

test("adding text states the latest version, and a failed version is superseded by name", async () => {
  const failing = { ...history, versions: [{ ...v1, hash_verified: false }], failing_version_ids: ["agr_txt_1"] };
  api.get.mockResolvedValue({ data: failing });
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  expect(screen.getByTestId("agreement-text-failing")).toBeInTheDocument();
  expect(screen.queryByTestId("agreement-explain-1")).toBeNull();  // a failing version is never offered for explanation
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "New text" } });
  fireEvent.click(screen.getByTestId("agreement-text-save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/document-signatures/templates/t-1/texts",
    { text: "New text", expected_latest_version: 1, supersede_failed_version_id: "agr_txt_1" }));
});

test("a shown text names its version and is cleared once a new version is saved", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("agreement-texts/")
    ? { ...v1, text: "Wear a helmet." } : history }));
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByText("Read"));
  expect(await screen.findByTestId("agreement-text-shown")).toHaveTextContent("Version 1 · aaaaaaaaaaaa");
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "Newer text" } });
  fireEvent.click(screen.getByTestId("agreement-text-save"));
  await waitFor(() => expect(screen.queryByTestId("agreement-text-shown")).toBeNull());
});

const v2 = { id: "agr_txt_2", version: 2, sha256: "b".repeat(64), hash_verified: true };
const twoVersions = { ...history, versions: [v2, v1], latest_version: 2 };
const requestIds = () => api.post.mock.calls.filter(([url]) => url.endsWith("/prepare")).map(([, body]) => body.request_id);

test("a lost answer is asked again under the same request id; a finished one or another version gets a new id", async () => {
  let receipts = 0;
  api.get.mockImplementation((url) => {
    if (!url.includes("create-receipts")) return Promise.resolve({ data: twoVersions });
    receipts += 1;
    return receipts === 1 ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: explanation });
  });
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  await screen.findByTestId("agreement-text-message");
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  await screen.findByTestId("agreement-explanation");
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  await waitFor(() => expect(requestIds()).toHaveLength(3));
  await waitFor(() => expect(screen.getByTestId("agreement-explain-2")).not.toBeDisabled());
  fireEvent.click(screen.getByTestId("agreement-explain-2"));
  await waitFor(() => expect(requestIds()).toHaveLength(4));
  const [lost, retried, afterSuccess, other] = requestIds();
  expect(retried).toBe(lost);
  expect(afterSuccess).not.toBe(lost);
  expect(other).not.toBe(afterSuccess);
});

test.each([
  ["running", "still being prepared"],
  ["extraction_outcome_unknown", "could not be prepared. You can ask again"],
])("a %s answer is not shown and says why", async (status, text) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { job: { status } } : history }));
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  expect(await screen.findByTestId("agreement-text-message")).toHaveTextContent(text);
  expect(screen.queryByTestId("agreement-explanation")).toBeNull();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  await waitFor(() => expect(requestIds()).toHaveLength(2));
  const [first, second] = requestIds();
  expect(second === first).toBe(status === "running");  // only a running job keeps its id
});

test("not configured is said plainly", async () => {
  api.get.mockResolvedValue({ data: history });
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: { message: "AI explanation is not configured here. Read the stored agreement text itself. (A review aid, not legal advice.)" } } } });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  expect(await screen.findByTestId("agreement-text-message")).toHaveTextContent("not configured here");
});

test("the label is the fixed text and the full hash and version id are cited, whatever the server sends", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { ...explanation, label: "" } : history }));
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.click(screen.getByTestId("agreement-explain-1"));
  expect(await screen.findByTestId("agreement-explanation-label")).toHaveTextContent("A review aid, not legal advice");
  expect(screen.getByTestId("agreement-explanation")).toHaveTextContent("id agr_txt_1");
  expect(screen.getByTitle("a".repeat(64))).toBeInTheDocument();
  fireEvent.click(screen.getByText("Read"));
  await waitFor(() => expect(screen.queryByTestId("agreement-explanation")).toBeNull());
});

test("a passing failure on refresh keeps the panel; the buttons and text box are named", async () => {
  let reads = 0;
  api.get.mockImplementation(() => (reads++ === 0 ? Promise.resolve({ data: history }) : Promise.reject({ response: { status: 500 } })));
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  expect(screen.getByTestId("agreement-text-toggle")).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("button", { name: "Read version 1 of General liability waiver" })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox", { name: "New agreement text for General liability waiver" }), { target: { value: "x" } });
  fireEvent.click(screen.getByTestId("agreement-text-save"));
  expect(await screen.findByTestId("agreement-text-message")).toHaveTextContent("could not be refreshed");
  expect(screen.getByTestId("agreement-version-1")).toBeInTheDocument();
});

test("each version keeps its own lost request id while another version is asked", async () => {
  let receipts = 0;
  api.get.mockImplementation((url) => {
    if (!url.includes("create-receipts")) return Promise.resolve({ data: twoVersions });
    receipts += 1;
    return Promise.reject({ response: { status: 503 } });  // every answer lost
  });
  api.post.mockResolvedValue({ data: {} });
  render(<AgreementTextCard template={template} />);
  await openCard();
  for (const n of [1, 2, 1]) {
    await waitFor(() => expect(screen.getByTestId(`agreement-explain-${n}`)).not.toBeDisabled());
    fireEvent.click(screen.getByTestId(`agreement-explain-${n}`));
    await waitFor(() => expect(receipts).toBeGreaterThan(0));
  }
  await waitFor(() => expect(requestIds()).toHaveLength(3));
  const [v1First, v2First, v1Again] = requestIds();
  expect(v1Again).toBe(v1First);
  expect(v2First).not.toBe(v1First);
  expect(screen.getByRole("button", { name: /^Explain version 2 of General liability waiver/ })).toBeInTheDocument();
});

test.each([403, 404])("a refresh answered %s hides the panel", async (status) => {
  let reads = 0;
  api.get.mockImplementation(() => (reads++ === 0 ? Promise.resolve({ data: history }) : Promise.reject({ response: { status } })));
  api.post.mockResolvedValue({ data: {} });
  const { container } = render(<AgreementTextCard template={template} />);
  await openCard();
  fireEvent.change(screen.getByTestId("agreement-text-draft"), { target: { value: "x" } });
  fireEvent.click(screen.getByTestId("agreement-text-save"));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});
