import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockRole = "horse_owner";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: mockRole } }) }));
import { api } from "../lib/api";
import CertificateVetName from "./CertificateVetName";
import MigrationSourceReview from "./onboarding/MigrationSourceReview";

const QUESTION = "AI has trouble reading vet names on Coggins and health certificates. What is the veterinarian's name on this one?";
const job = (certificate, over = {}) => ({ id: "job1", output_version: "a".repeat(64), draft_result: { care_evidence: { certificate }, review_questions: [QUESTION] }, ...over });
const unread = { type: "coggins", veterinarian_name: null, veterinarian_name_clear: false };
const answered = { veterinarian_name: "Dr. Pell", entry: "typed" };
const show = (value, earlierName) => render(<MemoryRouter><CertificateVetName job={value} earlierName={earlierName} /></MemoryRouter>);
const owned = { data: { items: [{ id: "h/1", name: "Juniper", owned: true }, { id: "h2", name: "A horse they only ride" }, { id: "h3", name: "Ward", guarded: true }] } };
const type = (text) => fireEvent.change(screen.getByTestId("certificate-vet-name-input-job1"), { target: { value: text } });

beforeEach(() => { jest.clearAllMocks(); mockRole = "horse_owner"; api.get.mockResolvedValue(owned); });

test.each([[undefined], [null], [{ type: "coggins", veterinarian_name: "Dr. Read", veterinarian_name_clear: true }]])("a draft that did not ask shows nothing: %j", (certificate) => {
  show(job(certificate));
  expect(screen.queryByTestId("certificate-vet-name-job1")).toBeNull();
  expect(api.get).not.toHaveBeenCalled();
});

test("the name is saved against the reviewed draft and then leads to the horse's documents", async () => {
  api.post.mockResolvedValue({ data: { job: { certificate_answer: answered } } });
  show(job(unread));
  expect(screen.getByTestId("certificate-vet-name-save-job1")).toBeDisabled();
  type(" Dr. Pell ");
  fireEvent.click(screen.getByTestId("certificate-vet-name-save-job1"));
  expect(await screen.findByText("Saved as you typed it. It is not sent to AI.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/job1/certificate-vet-name", { expected_output_version: "a".repeat(64), veterinarian_name: " Dr. Pell " });
  expect(screen.getByTestId("certificate-vet-name-input-job1")).toHaveValue("Dr. Pell");
  fireEvent.change(await screen.findByTestId("certificate-vet-name-horse-job1"), { target: { value: "h/1" } });
  expect(api.get).toHaveBeenCalledWith("/owner/horses");
  expect(screen.getByRole("option", { name: "Ward" })).toBeInTheDocument();
  expect(screen.queryByRole("option", { name: "A horse they only ride" })).toBeNull();
  expect(screen.getByTestId("certificate-vet-name-link-job1")).toHaveAttribute("href", "/owner/horses/h%2F1?certificate_job=job1#owner-horse-documents");
  expect(screen.getByText(/choose the file again/)).toBeInTheDocument();
});

test("a saved answer comes back with the draft, and unchanged text can't be saved again", async () => {
  show(job(unread, { certificate_answer: answered }));
  expect(screen.getByTestId("certificate-vet-name-input-job1")).toHaveValue("Dr. Pell");
  expect(screen.getByTestId("certificate-vet-name-save-job1")).toBeDisabled();
  await screen.findByTestId("certificate-vet-name-horse-job1");
});

test("staff who keep a horse here get theirs, on the page their role opens", async () => {
  mockRole = "barn_owner";
  api.get.mockResolvedValue({ data: [{ id: "mine", name: "Mine", secondary_owner_ids: ["u1"] }, { id: "theirs", name: "Theirs", owner_id: "u2" }] });
  show(job(unread, { certificate_answer: answered }));
  fireEvent.change(await screen.findByTestId("certificate-vet-name-horse-job1"), { target: { value: "mine" } });
  expect(api.get).toHaveBeenCalledWith("/horses");
  expect(screen.queryByRole("option", { name: "Theirs" })).toBeNull();
  expect(screen.getByTestId("certificate-vet-name-link-job1")).toHaveAttribute("href", "/horses/mine?tab=care&certificate_job=job1#staff-horse-documents");
});

test("someone with no horse to add it to is told where the name stays", async () => {
  mockRole = "barn_manager";
  api.get.mockResolvedValue({ data: [{ id: "theirs", name: "Theirs", owner_id: "u2" }] });
  show(job(unread, { certificate_answer: answered }));
  expect(await screen.findByText(/This name stays on this draft/)).toBeInTheDocument();
  expect(screen.queryByTestId("certificate-vet-name-horse-job1")).toBeNull();
});

test("a rejected draft asks nothing", () => {
  show(job(unread, { review_status: "rejected" }));
  expect(screen.queryByTestId("certificate-vet-name-job1")).toBeNull();
});

test("the server's reason for refusing is shown", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This draft was rejected" } } });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-save-job1"));
  expect(await screen.findByRole("alert")).toHaveTextContent("This draft was rejected");
});

describe("a private workflow's follow-up", () => {
  const first = job(unread, { certificate_answer: answered });
  const next = job(unread, { id: "job2", output_version: "b".repeat(64) });
  const panel = (value, earlier) => <MemoryRouter><MigrationSourceReview job={value} earlierVetName={earlier} /></MemoryRouter>;

  test("the new draft starts unsaved, offering the earlier name to save on it", async () => {
    api.post.mockResolvedValue({ data: { job: { certificate_answer: answered } } });
    const { rerender } = render(panel(first));
    expect(screen.getByRole("status")).toHaveTextContent("Saved as you typed it");
    rerender(panel(next, "Dr. Pell"));
    expect(screen.getByTestId("certificate-vet-name-input-job2")).toHaveValue("Dr. Pell");
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText(/Save it to keep it with this draft/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("certificate-vet-name-save-job2"));
    await screen.findByRole("status");
    expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/job2/certificate-vet-name", { expected_output_version: "b".repeat(64), veterinarian_name: "Dr. Pell" });
  });

  test("an earlier response keeps its saved name reachable, even if the newer draft stops asking", async () => {
    render(<MemoryRouter><MigrationSourceReview job={first} previous /></MemoryRouter>);
    expect(screen.getByText("Vet's name you gave: Dr. Pell")).toBeInTheDocument();
    expect(screen.queryByTestId("certificate-vet-name-input-job1")).toBeNull();
    fireEvent.change(await screen.findByTestId("certificate-vet-name-horse-job1"), { target: { value: "h/1" } });
    expect(screen.getByTestId("certificate-vet-name-link-job1")).toHaveAttribute("href", expect.stringContaining("certificate_job=job1"));
  });

  test("the question sits with its box, not in the list, and an earlier response shows no box", () => {
    const { rerender } = render(panel(next));
    expect(screen.queryByText("Questions to resolve")).toBeNull();
    expect(screen.getByLabelText(QUESTION)).toBeInTheDocument();
    rerender(<MemoryRouter><MigrationSourceReview job={next} previous /></MemoryRouter>);
    expect(screen.queryByTestId("certificate-vet-name-job2")).toBeNull();
    expect(screen.getByText("Questions to resolve")).toBeInTheDocument();
  });
});

test("a failed save says so and keeps what was typed", async () => {
  api.post.mockRejectedValue({ response: { status: 500 } });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-save-job1"));
  expect(await screen.findByRole("alert")).toHaveTextContent("The name was not saved");
  expect(screen.getByTestId("certificate-vet-name-input-job1")).toHaveValue("Dr. Pell");
  expect(screen.queryByRole("status")).toBeNull();
});

test("a changed draft asks for a reload", async () => {
  api.post.mockRejectedValue({ response: { status: 409 } });
  show(job(unread));
  type("Dr. Pell");
  fireEvent.click(screen.getByTestId("certificate-vet-name-save-job1"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Reload it");
});

test("if the horses can't be read, the saved name is still safe and the page says so", async () => {
  api.get.mockRejectedValue(new Error("down"));
  show(job(unread, { certificate_answer: answered }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("saved on this draft"));
});
