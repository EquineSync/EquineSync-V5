// FF-11-R005 (#1615; lead CQ10, #1700): publishing and approving an owner update show the exact owner-facing copy and
// who will read it first, then send exactly that, under one request id that a retry reuses.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s, activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "mgr", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../hooks/useOwnerUpdateRecoveryContexts", () => () => ({ items: [] }));
jest.mock("./OwnerUpdateEditors", () => ({
  OwnerUpdateEditor: ({ update, onSuccess }) => (update ? <button data-testid={`mock-edit-save-${update.id}`} onClick={onSuccess}>Save edit</button> : null),
  ReviewNoteEditor: () => null }));
jest.mock("./CitedSummary", () => ({ __esModule: true, default: () => null, useSummaryOffered: () => false }));
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: () => () => {} }));
jest.mock("../lib/ownerNeeded", () => ({ withMergedHorses: (config) => config }));

import { api } from "../lib/api";
import HorseOwnerUpdates from "./HorseOwnerUpdates";
import ReviewQueue from "../pages/ReviewQueue";

const SHOWN = { update_id: "u1", horse_id: "h1", body: "Mercury finished the evening hand-walk.", reviewed_version: "v3",
  audience_user_ids: ["own"], audience: [{ id: "own", name: "Olive Owner" }] };
const DRAFT = { id: "u1", horse_id: "h1", body: SHOWN.body, kind: "routine", visibility: "owner_facing", status: "draft",
  sensitive: false, created_at: "2026-12-05", updated_at: "v3" };

function serve(list) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: SHOWN });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: list });
    return Promise.resolve({ data: [] });
  });
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("Publish shows the exact copy and who reads it, and confirming sends exactly that", async () => {
  serve([DRAFT]);
  api.post.mockResolvedValue({ data: { ...DRAFT, status: "published" } });
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  expect(await screen.findByTestId("update-publish-confirm-u1-copy")).toHaveTextContent(SHOWN.body);
  expect(screen.getByTestId("update-publish-confirm-u1-audience")).toHaveTextContent("Read by: Olive Owner");
  expect(api.post).not.toHaveBeenCalled();   // nothing is published before the confirmation
  await userEvent.click(screen.getByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-updates/u1/publish", {
    request_id: expect.stringMatching(/^pub-[A-Za-z0-9_-]{6,}$/), reviewed_version: "v3", body: SHOWN.body,
    audience_user_ids: ["own"] }, expect.anything()));
});

test("a confirmation that failed in transit is retried under the same request id", async () => {
  serve([DRAFT]);
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: { ...DRAFT, status: "published" } });
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  await userEvent.click(await screen.findByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await userEvent.click(await screen.findByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("a publication refused as changed since the preview closes it, to be reviewed again", async () => {
  serve([DRAFT]);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This update changed since you reviewed it." } } });
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  await userEvent.click(await screen.findByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(screen.queryByTestId("update-publish-confirm-u1")).not.toBeInTheDocument());
  expect(api.post).toHaveBeenCalledTimes(1);
});

// The independent review of B (8 Dec 2026): a 409 means the update changed on the server, so the list row this screen
// holds is stale. Reviewing it again must show the current copy, not wait for a reload.
function changedOnTheServer(status) {
  const server = { row: { ...DRAFT, status, author_user_id: "tr" }, shown: SHOWN };
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: server.shown });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [server.row] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementationOnce(() => {   // someone else edited it after this preview: v4 now
    server.row = { ...server.row, body: "Mercury was lame on the walk.", updated_at: "v4" };
    server.shown = { ...SHOWN, body: "Mercury was lame on the walk.", reviewed_version: "v4" };
    return Promise.reject({ response: { status: 409, data: { detail: "This update changed since you reviewed it." } } });
  });
}

test("after a publication refused as changed, Publish again shows the current copy", async () => {
  changedOnTheServer("draft");
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  await userEvent.click(await screen.findByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(screen.queryByTestId("update-publish-confirm-u1")).not.toBeInTheDocument());
  await userEvent.click(screen.getByTestId("update-publish-u1"));   // review it again, as the refusal says
  expect(await screen.findByTestId("update-publish-confirm-u1-copy")).toHaveTextContent("Mercury was lame on the walk.");
});

test("after an approval refused as changed, Approve again shows the current copy", async () => {
  changedOnTheServer("pending_review");
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  await userEvent.click(await screen.findByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(screen.queryByTestId("review-approve-confirm-u1")).not.toBeInTheDocument());
  await userEvent.click(screen.getByTestId("review-approve-u1"));
  expect(await screen.findByTestId("review-approve-confirm-u1-copy")).toHaveTextContent("Mercury was lame on the walk.");
});

test("Approve in the review queue shows the exact copy and who reads it, and confirming sends exactly that", async () => {
  serve([{ ...DRAFT, status: "pending_review", author_user_id: "tr" }]);
  api.post.mockResolvedValue({ data: { ...DRAFT, status: "published" } });
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  expect(await screen.findByTestId("review-approve-confirm-u1-copy")).toHaveTextContent(SHOWN.body);
  expect(screen.getByTestId("review-approve-confirm-u1-audience")).toHaveTextContent("Read by: Olive Owner");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-updates/u1/approve", {
    request_id: expect.stringMatching(/^pub-/), reviewed_version: "v3", body: SHOWN.body, audience_user_ids: ["own"] },
    expect.anything()));
});


test("an edit to the draft hides a publication preview shown before it", async () => {
  let list = [DRAFT];
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: SHOWN });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: list });
    return Promise.resolve({ data: [] });
  });
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  await screen.findByTestId("update-publish-confirm-u1");
  list = [{ ...DRAFT, body: "Mercury was lame on the walk.", updated_at: "v4" }];   // saved by the editor
  await userEvent.click(screen.getByTestId("mock-edit-save-u1"));
  await waitFor(() => expect(screen.queryByTestId("update-publish-confirm-u1")).not.toBeInTheDocument());
  expect(api.post).not.toHaveBeenCalled();
});

test("an approval that failed in transit is retried under the same request id, and a 409 closes it", async () => {
  serve([{ ...DRAFT, status: "pending_review", author_user_id: "tr" }]);
  api.post.mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: "This update changed since you reviewed it." } } });
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  await userEvent.click(await screen.findByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await userEvent.click(await screen.findByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
  await waitFor(() => expect(screen.queryByTestId("review-approve-confirm-u1")).not.toBeInTheDocument());
});

test("a resubmission while the approval is open hides the copy shown before it", async () => {
  let list = [{ ...DRAFT, status: "pending_review", author_user_id: "tr" }];
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: SHOWN });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: list });
    return Promise.resolve({ data: [] });
  });
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  await screen.findByTestId("review-approve-confirm-u1");
  list = [{ ...DRAFT, status: "pending_review", author_user_id: "tr", body: "Mercury was lame on the walk.", updated_at: "v5" }];
  act(() => { window.dispatchEvent(new Event("owner-updates-changed")); });   // sent back and resubmitted meanwhile
  await waitFor(() => expect(screen.queryByTestId("review-approve-confirm-u1")).not.toBeInTheDocument());
  expect(api.post).not.toHaveBeenCalled();
});

test("an internal note's preview says no owner reads it", async () => {
  serve([{ ...DRAFT, visibility: "internal" }]);
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: { ...SHOWN, visibility: "internal", audience_user_ids: [], audience: [] } });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [{ ...DRAFT, visibility: "internal" }] });
    return Promise.resolve({ data: [] });
  });
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  expect(await screen.findByTestId("update-publish-confirm-u1-audience")).toHaveTextContent("An internal note: no owner reads it.");
});
