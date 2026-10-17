import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import AiProviderPersistence, { AiPersistenceDisclosure } from "./AiProviderPersistence";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const pendingJob = () => ({ id: "a7-private-job", provider_persistence_policy: "responses-store-false-v1", provider_file_cleanup: {
  status: "cleanup_pending", attempt_count: 1, attempt_limit: 3, retry_allowed: true,
  attempts: [{ request_id: "initial_cleanup", outcome: "provider_response_unconfirmed" }],
} });
function Mounted({ initial = pendingJob() }) {
  const [job, setJob] = useState(initial);
  return <AiProviderPersistence job={job} onUpdated={setJob} />;
}
beforeEach(() => {
  jest.clearAllMocks();
  Object.defineProperty(global, "crypto", { configurable: true, value: { randomUUID: jest.fn(() => "synthetic-cleanup-01") } });
});

test("disclosure distinguishes response storage, abuse monitoring, and retained private source", () => {
  render(<AiPersistenceDisclosure />);
  expect(screen.getByText(/New AI requests/)).toHaveTextContent("Provider abuse-monitoring retention may still apply");
  expect(screen.getByText(/New AI requests/)).toHaveTextContent("cleanup does not erase them");
});

test("pending cleanup retries only the named job and displays bounded provider acknowledgment", async () => {
  api.post.mockResolvedValue({ data: { job: { ...pendingJob(), provider_file_cleanup: {
    status: "confirmed_deleted", attempt_count: 2, attempt_limit: 3, retry_allowed: false,
    attempts: [{ request_id: "cleanup_synthetic-cleanup-01", outcome: "provider_confirmed_deleted" }],
  } } } });
  render(<Mounted />);
  fireEvent.click(screen.getByRole("button", { name: "Retry provider file cleanup" }));
  await screen.findByText(/OpenAI acknowledged deletion/);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/ai/draft-jobs/a7-private-job/provider-file-cleanup", { request_id: "cleanup_synthetic-cleanup-01" });
  expect(screen.getByText(/OpenAI acknowledged deletion/)).toHaveTextContent("not independent verification");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("unknown response checks exact receipt through GET and never repeats extraction or DELETE automatically", async () => {
  api.post.mockRejectedValue(new Error("Synthetic response loss"));
  api.get.mockResolvedValueOnce({ data: { job: pendingJob() } }).mockResolvedValueOnce({ data: { job: {
    ...pendingJob(), provider_file_cleanup: { ...pendingJob().provider_file_cleanup, attempt_count: 2,
      attempts: [{ request_id: "cleanup_synthetic-cleanup-01", outcome: "provider_response_unconfirmed" }],
    },
  } } });
  render(<Mounted />);
  fireEvent.click(screen.getByRole("button", { name: "Retry provider file cleanup" }));
  await screen.findByText(/Cleanup outcome could not be confirmed/);
  fireEvent.click(screen.getByRole("button", { name: "Check cleanup status" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await screen.findByRole("button", { name: "Check cleanup status" });
  // A read before the exact claim is visible does not release a new POST.
  expect(screen.queryByRole("button", { name: "Retry provider file cleanup" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check cleanup status" }));
  await screen.findByRole("button", { name: "Retry provider file cleanup" });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls).toEqual([["/ai/draft-jobs/a7-private-job"], ["/ai/draft-jobs/a7-private-job"]]);
});

test("rapid duplicate clicks send one request while the first outcome is pending", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  render(<Mounted />);
  const button = screen.getByRole("button", { name: "Retry provider file cleanup" });
  fireEvent.click(button); fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: { job: { ...pendingJob(), provider_file_cleanup: { ...pendingJob().provider_file_cleanup, status: "cleanup_in_progress", retry_allowed: false } } } });
  await screen.findByRole("button", { name: "Check cleanup status" });
});

test.each(["upload_outcome_unknown", "in_use", "cleanup_in_progress"])("%s shows truthful held state and offers only a read", async (status) => {
  const job = { ...pendingJob(), provider_file_cleanup: { ...pendingJob().provider_file_cleanup, status, retry_allowed: false } };
  api.get.mockResolvedValue({ data: { job } });
  render(<Mounted initial={job} />);
  fireEvent.click(screen.getByRole("button", { name: "Check cleanup status" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(api.post).not.toHaveBeenCalled();
});

test("attempt limit and historical unknown status never manufacture cleanup permission", () => {
  const { unmount } = render(<Mounted initial={{ ...pendingJob(), provider_file_cleanup: { ...pendingJob().provider_file_cleanup, attempt_count: 3, retry_allowed: false } }} />);
  expect(screen.getByText(/attempt limit is reached/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry provider file cleanup" })).not.toBeInTheDocument();
  unmount(); render(<Mounted initial={{ id: "historical" }} />);
  expect(screen.getByText(/storage policy was not recorded/)).toBeInTheDocument();
  expect(screen.getByText(/cleanup was not recorded/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("unmount ignores a late response and remounted in-flight journal stays held", async () => {
  let finish; const changed = jest.fn();
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const { unmount } = render(<AiProviderPersistence job={pendingJob()} onUpdated={changed} />);
  fireEvent.click(screen.getByRole("button", { name: "Retry provider file cleanup" }));
  unmount();
  finish({ data: { job: pendingJob() } });
  await Promise.resolve();
  expect(changed).not.toHaveBeenCalled();
  render(<Mounted initial={{ ...pendingJob(), provider_file_cleanup: { ...pendingJob().provider_file_cleanup, status: "cleanup_in_progress", retry_allowed: false } }} />);
  expect(screen.getByRole("button", { name: "Check cleanup status" })).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});


test("expired recorded attempt releases only an explicit new retry after the exact receipt is read", async () => {
  global.crypto.randomUUID.mockReturnValueOnce("synthetic-cleanup-01").mockReturnValueOnce("synthetic-cleanup-02");
  const expired = { ...pendingJob(), provider_file_cleanup: {
    ...pendingJob().provider_file_cleanup, status: "cleanup_in_progress", attempt_count: 2,
    retry_allowed: true, attempts: [{ request_id: "cleanup_synthetic-cleanup-01", outcome: "pending" }],
  } };
  api.post.mockRejectedValueOnce(new Error("Synthetic final journal response loss"))
    .mockResolvedValueOnce({ data: { job: { ...expired, provider_file_cleanup: {
      ...expired.provider_file_cleanup, status: "confirmed_deleted", attempt_count: 3, retry_allowed: false,
      attempts: [...expired.provider_file_cleanup.attempts, { request_id: "cleanup_synthetic-cleanup-02", outcome: "provider_confirmed_deleted" }],
    } } } });
  api.get.mockResolvedValueOnce({ data: { job: pendingJob() } }).mockResolvedValueOnce({ data: { job: expired } });
  render(<Mounted />);
  fireEvent.click(screen.getByRole("button", { name: "Retry provider file cleanup" }));
  await screen.findByText(/Cleanup outcome could not be confirmed/);
  fireEvent.click(screen.getByRole("button", { name: "Check cleanup status" }));
  await screen.findByText(/Cleanup status refreshed/);
  // Even server permission cannot release a request whose exact claim is not yet visible.
  expect(screen.queryByRole("button", { name: "Retry provider file cleanup" })).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Check cleanup status" }));
  await screen.findByRole("button", { name: "Retry provider file cleanup" });
  expect(api.post).toHaveBeenCalledTimes(1); // GET never automatically retries DELETE.
  fireEvent.click(screen.getByRole("button", { name: "Retry provider file cleanup" }));
  await screen.findByText(/OpenAI acknowledged deletion/);
  expect(api.post.mock.calls).toEqual([
    ["/ai/draft-jobs/a7-private-job/provider-file-cleanup", { request_id: "cleanup_synthetic-cleanup-01" }],
    ["/ai/draft-jobs/a7-private-job/provider-file-cleanup", { request_id: "cleanup_synthetic-cleanup-02" }],
  ]);
  expect(api.get.mock.calls).toEqual([["/ai/draft-jobs/a7-private-job"], ["/ai/draft-jobs/a7-private-job"]]);
});
