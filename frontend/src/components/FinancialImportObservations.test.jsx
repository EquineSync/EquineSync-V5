import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import FinancialImportObservations, { FinancialObservationHandoff } from "./FinancialImportObservations";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";

let mockUser, mockBarn;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockBarn } }));
const job = { id: "source", source_type: "invoice", output_version: "a".repeat(64) };
const row = { id: "observation", protocol: "financial-import-observation-v1", state: "unverified", job_id: job.id,
  output_version: job.output_version, observation: { source_claim: "paid", basis: ["Screenshot says $40 paid"], questions: ["Match to an existing invoice?"] } };
const mount = component => render(<MemoryRouter>{component}</MemoryRouter>);
beforeEach(() => {
  jest.clearAllMocks(); mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" }; mockBarn = "barn";
  api.post.mockResolvedValue({ data: row });
  api.get.mockResolvedValue({ data: { protocol: row.protocol, observations: [row] } });
});

test("explicit handoff retains only exact source reference and opens the owning workspace", async () => {
  mount(<FinancialObservationHandoff job={job} />);
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByText(/seven-year financial consent/)).toHaveTextContent('Deleting the original AI draft does not delete this copy.');
  fireEvent.click(screen.getByRole("button", { name: "Keep unverified observation" }));
  expect(await screen.findByRole("link", { name: "Open financial import review" })).toHaveAttribute("href", "/billing#financial-import-review");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/billing/import-observations", { job_id: job.id, output_version: job.output_version, confirm_unverified: true }, { headers: { "X-Active-Barn": "barn" } });
  expect(screen.getByRole("button", { name: "Keep unverified observation" })).toBeDisabled();
  expect(screen.getByText(/No payment was recorded/)).toBeInTheDocument();
});

test("unknown outcome requires receipt check; exact retained receipt never posts again", async () => {
  api.post.mockRejectedValue(new Error("Response lost"));
  api.get.mockResolvedValue({ data: { protocol: row.protocol, observation: row } });
  mount(<FinancialObservationHandoff job={job} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep unverified observation" }));
  await screen.findByText(/save outcome is not confirmed/);
  expect(screen.getByRole("button", { name: "Keep unverified observation" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Check saved observation" }));
  await screen.findByText(/already kept privately/);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Keep unverified observation" })).toBeDisabled();
});

test("financial workspace labels screenshot claim as unverified and offers no payment action", async () => {
  mount(<FinancialImportObservations />);
  expect(api.get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Load my import observations" }));
  await screen.findByText("Source claim (not verified): paid");
  expect(screen.getByText("Screenshot says $40 paid")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /pay|charge|mark paid/i })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["trainer", "rider", "horse_owner", "parent", "groom", "working_student"])("%s gains no facility financial tool or calls", role => {
  mockUser.role = role; mount(<><FinancialImportObservations /><FinancialObservationHandoff job={job} /></>);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("minor issuer is denied", () => {
  mockUser.minor_status = "minor_13_to_17"; mount(<FinancialImportObservations />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("context change hides prior private response even when it resolves late", async () => {
  let resolve; api.get.mockImplementation(() => new Promise(r => { resolve = r; }));
  const view = mount(<FinancialImportObservations />);
  fireEvent.click(screen.getByRole("button", { name: "Load my import observations" }));
  mockBarn = "other"; view.rerender(<MemoryRouter><FinancialImportObservations /></MemoryRouter>);
  await act(async () => { resolve({ data: { protocol: row.protocol, observations: [row] } }); });
  expect(screen.queryByText("Screenshot says $40 paid")).not.toBeInTheDocument();
});

test("session seal hides private evidence and blocks stale action response", async () => {
  let resolve; api.post.mockImplementation(() => new Promise(r => { resolve = r; }));
  mount(<FinancialObservationHandoff job={job} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep unverified observation" }));
  await act(async () => { await sealRecovery(); });
  await act(async () => { resolve({ data: row }); });
  expect(screen.getByText(/Private financial review is locked/)).toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

test("revoked response clears prior evidence and does not offer retry", async () => {
  mount(<FinancialImportObservations />);
  fireEvent.click(screen.getByRole("button", { name: "Load my import observations" }));
  await screen.findByText("Screenshot says $40 paid");
  api.get.mockRejectedValue({ response: { status: 403 } });
  fireEvent.click(screen.getByRole("button", { name: "Load my import observations" }));
  await screen.findByText(/Financial review is unavailable/);
  expect(screen.queryByText("Screenshot says $40 paid")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Load my import observations" })).toBeDisabled();
});

test("different output version clears old receipt state", async () => {
  const view = mount(<FinancialObservationHandoff job={job} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep unverified observation" }));
  await screen.findByRole("link", { name: "Open financial import review" });
  view.rerender(<MemoryRouter><FinancialObservationHandoff job={{ ...job, output_version: "b".repeat(64) }} /></MemoryRouter>);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Keep unverified observation" })).toBeEnabled();
});
