import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockRole = "horse_owner";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: mockRole } }) }));
import { api } from "../lib/api";
import CertificateVetName from "./CertificateVetName";

const job = (certificate, over = {}) => ({ id: "job1", output_version: "a".repeat(64), draft_result: { care_evidence: { certificate } }, ...over });
const unread = { type: "coggins", veterinarian_name: null, veterinarian_name_clear: false };
const answered = { veterinarian_name: "Dr. Pell", entry: "typed" };
const show = (value) => render(<MemoryRouter><CertificateVetName job={value} /></MemoryRouter>);
const type = (text) => fireEvent.change(screen.getByTestId("certificate-vet-name-input-job1"), { target: { value: text } });

beforeEach(() => { jest.clearAllMocks(); mockRole = "horse_owner"; api.get.mockResolvedValue({ data: [{ id: "h/1", name: "Juniper" }] }); });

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
  expect(screen.getByTestId("certificate-vet-name-link-job1")).toHaveAttribute("href", "/owner/horses/h%2F1?certificate_job=job1");
  expect(screen.getByText(/choose the file again/)).toBeInTheDocument();
});

test("a saved answer comes back with the draft, and unchanged text can't be saved again", async () => {
  show(job(unread, { certificate_answer: answered }));
  expect(screen.getByTestId("certificate-vet-name-input-job1")).toHaveValue("Dr. Pell");
  expect(screen.getByTestId("certificate-vet-name-save-job1")).toBeDisabled();
  await screen.findByTestId("certificate-vet-name-horse-job1");
});

test("someone who can't add a horse document is told where the name stays", () => {
  mockRole = "barn_manager";
  show(job(unread, { certificate_answer: answered }));
  expect(screen.getByText(/This name stays on this draft/)).toBeInTheDocument();
  expect(screen.queryByTestId("certificate-vet-name-horse-job1")).toBeNull();
  expect(api.get).not.toHaveBeenCalled();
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
