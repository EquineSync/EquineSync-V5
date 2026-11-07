import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import CertificateVetName from "./CertificateVetName";
import MigrationSourceReview from "./onboarding/MigrationSourceReview";

const QUESTION = "AI has trouble reading vet names on Coggins and health certificates. What is the veterinarian's name on this one?";
const job = (certificate, over = {}) => ({ id: "job1", output_version: "a".repeat(64), draft_result: { care_evidence: { certificate }, review_questions: [QUESTION] }, ...over });
const unread = { type: "coggins", veterinarian_name: null, veterinarian_name_clear: false };
const answered = { veterinarian_name: "Dr. Pell", entry: "typed" };
const show = (value, earlierName) => render(<CertificateVetName job={value} earlierName={earlierName} />);
const type = (text) => fireEvent.change(screen.getByTestId("certificate-vet-name-job1-input"), { target: { value: text } });

beforeEach(() => { jest.clearAllMocks(); });

test.each([[undefined], [null], [{ type: "coggins", veterinarian_name: "Dr. Read", veterinarian_name_clear: true }]])("a draft that did not ask shows nothing: %j", (certificate) => {
  show(job(certificate));
  expect(screen.queryByTestId("certificate-vet-name-job1")).toBeNull();
});

test("the name is saved against the reviewed draft, and says what happens next", async () => {
  api.post.mockResolvedValue({ data: { job: { certificate_answer: answered } } });
  show(job(unread));
  expect(screen.getByTestId("certificate-vet-name-job1-save")).toBeDisabled();
  type(" Dr. Pell ");
  fireEvent.click(screen.getByTestId("certificate-vet-name-job1-save"));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved as you typed it. It is not sent to AI.");
  expect(screen.getByRole("status")).toHaveTextContent("the name is offered there for 30 days");
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/job1/certificate-vet-name", { expected_output_version: "a".repeat(64), veterinarian_name: " Dr. Pell " });
  expect(screen.getByTestId("certificate-vet-name-job1-input")).toHaveValue("Dr. Pell");
});

test("a saved answer comes back with the draft, and unchanged text can't be saved again", () => {
  show(job(unread, { certificate_answer: answered }));
  expect(screen.getByTestId("certificate-vet-name-job1-input")).toHaveValue("Dr. Pell");
  expect(screen.getByTestId("certificate-vet-name-job1-save")).toBeDisabled();
});

test("a name on a horse's documents is shown, not offered for change", () => {
  show(job(unread, { certificate_filed: { document_id: "hdoc_1", veterinarian_name: "Dr. Pell" } }));
  expect(screen.getByTestId("certificate-vet-name-job1")).toHaveTextContent("This certificate's vet's name, Dr. Pell, is on the horse's documents as you typed it. Correct it there.");
  expect(screen.queryByTestId("certificate-vet-name-job1-input")).toBeNull();
});

test("a rejected draft asks nothing", () => {
  show(job(unread, { review_status: "rejected" }));
  expect(screen.queryByTestId("certificate-vet-name-job1")).toBeNull();
});

test.each([[{ status: 409, data: { detail: "This draft was rejected" } }, "This draft was rejected"], [{ status: 404 }, "no longer available"], [{ status: 422 }, "Check the name"]])("the refusal says what is true: %j", async (response, text) => {
  api.post.mockRejectedValue({ response });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-job1-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
});

describe("a private workflow's follow-up", () => {
  const first = job(unread, { certificate_answer: answered });
  const next = job(unread, { id: "job2", output_version: "b".repeat(64) });
  const panel = (value, earlier) => <MigrationSourceReview job={value} earlierVetName={earlier} />;

  test("the new draft starts unsaved, offering the earlier name to save on it", async () => {
    api.post.mockResolvedValue({ data: { job: { certificate_answer: answered } } });
    const { rerender } = render(panel(first));
    expect(screen.getByRole("status")).toHaveTextContent("Saved as you typed it");
    rerender(panel(next, "Dr. Pell"));
    expect(screen.getByTestId("certificate-vet-name-job2-input")).toHaveValue("Dr. Pell");
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText(/Save it to keep it with this draft/)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("certificate-vet-name-job2-input"), { target: { value: "Dr. Pel" } });
    expect(screen.queryByText(/Save it to keep it with this draft/)).toBeNull();
    fireEvent.change(screen.getByTestId("certificate-vet-name-job2-input"), { target: { value: "Dr. Pell" } });
    fireEvent.click(screen.getByTestId("certificate-vet-name-job2-save"));
    await screen.findByRole("status");
    expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/job2/certificate-vet-name", { expected_output_version: "b".repeat(64), veterinarian_name: "Dr. Pell" });
  });

  test("the question sits with its box, not in the list, and an earlier response shows no box", () => {
    const { rerender } = render(panel(next));
    expect(screen.queryByText("Questions to resolve")).toBeNull();
    expect(screen.getByLabelText(QUESTION)).toBeInTheDocument();
    rerender(<MigrationSourceReview job={next} previous />);
    expect(screen.queryByTestId("certificate-vet-name-job2")).toBeNull();
    expect(screen.getByText("Questions to resolve")).toBeInTheDocument();
  });
});

test("a failed save says so and keeps what was typed", async () => {
  api.post.mockRejectedValue({ response: { status: 500 } });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-job1-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("The name was not saved");
  expect(screen.getByTestId("certificate-vet-name-job1-input")).toHaveValue("Dr. Pell");
  expect(screen.queryByRole("status")).toBeNull();
});

test("a changed draft with no reason given asks for a reload", async () => {
  api.post.mockRejectedValue({ response: { status: 409 } });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-job1-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Reload it");
});
