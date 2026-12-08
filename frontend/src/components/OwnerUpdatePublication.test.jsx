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

// B12 review D: another editor saved the update after this screen loaded it (v4 on the horse's page; sent back, edited
// and resubmitted as v5 in the queue), so the preview is newer than the row on screen. The row is brought up to date and
// the current copy shown, without a reload; the row and the copy confirmed are the same version.
function savedElsewhere(status, version) {
  const server = { row: { ...DRAFT, status, author_user_id: "tr" }, shown: SHOWN };
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: server.shown });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [server.row] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
  return () => {
    server.row = { ...server.row, body: "Mercury was lame on the walk.", updated_at: version };
    server.shown = { ...SHOWN, body: "Mercury was lame on the walk.", reviewed_version: version };
  };
}

test("B12 D: Publish on a row another editor has since saved shows the current copy and confirms that version", async () => {
  const save = savedElsewhere("draft", "v4");
  render(<HorseOwnerUpdates horseId="h1" />);
  await screen.findByTestId("update-publish-u1");
  save();
  await userEvent.click(screen.getByTestId("update-publish-u1"));
  expect(await screen.findByTestId("update-publish-confirm-u1-copy")).toHaveTextContent("Mercury was lame on the walk.");
  expect(screen.getByTestId("owner-update-row-u1")).not.toHaveTextContent(SHOWN.body);
  await userEvent.click(screen.getByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-updates/u1/publish",
    expect.objectContaining({ reviewed_version: "v4", body: "Mercury was lame on the walk." }), expect.anything()));
});

test("B12 D: Approve on a row resubmitted since the queue loaded shows the current copy and confirms that version", async () => {
  const resubmit = savedElsewhere("pending_review", "v5");
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await screen.findByTestId("review-approve-u1");
  resubmit();
  await userEvent.click(screen.getByTestId("review-approve-u1"));
  expect(await screen.findByTestId("review-approve-confirm-u1-copy")).toHaveTextContent("Mercury was lame on the walk.");
  expect(screen.getByTestId("review-row-u1")).not.toHaveTextContent(SHOWN.body);
  await userEvent.click(screen.getByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/owner-updates/u1/approve",
    expect.objectContaining({ reviewed_version: "v5", body: "Mercury was lame on the walk." }), expect.anything()));
});

// Control (passed before the change): a preview older than the row on screen is never offered for confirmation.
test.each(["draft", "pending_review"])("B12 D: a preview older than the %s row stays hidden", async (status) => {
  serve([{ ...DRAFT, status, author_user_id: "tr", body: "Mercury was lame on the walk.", updated_at: "v4" }]);   // SHOWN is v3
  render(status === "draft" ? <HorseOwnerUpdates horseId="h1" /> : <MemoryRouter><ReviewQueue /></MemoryRouter>);
  const open = status === "draft" ? "update-publish-u1" : "review-approve-u1";
  await userEvent.click(await screen.findByTestId(open));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.includes("publication-preview"))).toHaveLength(1));
  await waitFor(() => expect(screen.getByTestId(open)).toBeEnabled());
  expect(screen.queryByTestId(status === "draft" ? "update-publish-confirm-u1" : "review-approve-confirm-u1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

// B12 review E: two updates on one screen. While one update's publication (or approval) is on its way, a preview opened
// for another stays open, and each row's busy state is its own: finishing one never closes or frees the other.
const OTHER = { ...DRAFT, id: "u2", body: "Juniper had her shoes reset.", updated_at: "v9" };
const SHOWN_OTHER = { ...SHOWN, update_id: "u2", body: OTHER.body, reviewed_version: "v9" };
function twoRows(status) {
  const rows = [DRAFT, OTHER].map((row) => ({ ...row, status, author_user_id: "tr" }));
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: SHOWN });
    if (url.startsWith("/owner-updates/u2/publication-preview")) return Promise.resolve({ data: SHOWN_OTHER });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: rows });
    return Promise.resolve({ data: [] });
  });
  const sent = {};
  api.post.mockImplementationOnce(() => new Promise((resolve, reject) => Object.assign(sent, { resolve, reject })));
  return sent;
}
const finish = (sent, outcome) => act(async () => {
  if (outcome === "succeeds") sent.resolve({ data: {} });
  else sent.reject({ response: { status: 409, data: { detail: "This update changed since you reviewed it." } } });
});

// Each screen: [what is sent, open it, its confirmation].
const SCREENS = {
  "a publication": { status: "draft", page: () => <HorseOwnerUpdates horseId="h1" />, open: "update-publish", confirm: "update-publish-confirm" },
  "an approval": { status: "pending_review", page: () => <MemoryRouter><ReviewQueue /></MemoryRouter>, open: "review-approve", confirm: "review-approve-confirm" },
};
async function oneSentOtherOpen(kind) {
  const { status, page, open, confirm } = SCREENS[kind];
  const sent = twoRows(status);
  render(page());
  await userEvent.click(await screen.findByTestId(`${open}-u1`));
  await userEvent.click(await screen.findByTestId(`${confirm}-u1-confirm`));   // u1 on its way
  await userEvent.click(screen.getByTestId(`${open}-u2`));                     // u2's preview meanwhile
  expect(await screen.findByTestId(`${confirm}-u2-copy`)).toHaveTextContent(OTHER.body);
  return sent;
}

test.each([
  ["a publication", "succeeds"], ["a publication", "is refused as changed"],
  ["an approval", "succeeds"], ["an approval", "is refused as changed"],
])("B12 E: %s that %s leaves another update's open preview open and free", async (kind, outcome) => {
  const { confirm } = SCREENS[kind];
  const sent = await oneSentOtherOpen(kind);
  await finish(sent, outcome);
  await waitFor(() => expect(screen.queryByTestId(`${confirm}-u1`)).not.toBeInTheDocument());
  expect(screen.getByTestId(`${confirm}-u2-copy`)).toHaveTextContent(OTHER.body);
  expect(screen.getByTestId(`${confirm}-u2-confirm`)).toBeEnabled();
});

test.each(["a publication", "an approval"])("B12 E: %s on its way keeps its own row busy while another update's preview opens", async (kind) => {
  const { open, confirm } = SCREENS[kind];
  const sent = await oneSentOtherOpen(kind);
  expect(screen.getByTestId(`${open}-u1`)).toBeDisabled();
  expect(screen.getByTestId(`${confirm}-u2-confirm`)).toBeEnabled();
  await finish(sent, "succeeds");
  await waitFor(() => expect(screen.getByTestId(`${open}-u1`)).toBeEnabled());
});

// B12 review F: an internal note has no owner reader, so its confirmation is headed as an internal note, not "The owner
// will read", and the success says what happened. An owner-facing update keeps its heading and success (controls).
const INTERNAL = { ...SHOWN, visibility: "internal", audience_user_ids: [], audience: [] };
const OWNER_FACING = { ...SHOWN, visibility: "owner_facing" };
// #1888, the independent review of the successor: the packet's wording finding also names an empty audience. An
// owner-facing update no one reads yet is not headed "The owner will read", nor reported as published to the owner.
const NO_READERS = { ...SHOWN, visibility: "owner_facing", audience_user_ids: [], audience: [] };
const NONE_TOLD = "No one reads this horse's updates yet, so no one was told.";
function serveShown(shown, status) {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: shown });
    if (url.startsWith("/owner-updates")) return Promise.resolve({ data: [{ ...DRAFT, status, visibility: shown.visibility, author_user_id: "tr" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
}
test.each([
  ["an internal note", INTERNAL, "Internal note", "The owner will read", "Published as an internal note. No owner reads it.", "Published to the owner."],
  ["an owner-facing update (control)", OWNER_FACING, "The owner will read", "Internal note", "Published to the owner.", "Published as an internal note. No owner reads it."],
  ["an owner-facing update no one reads yet", NO_READERS, "No owner reads this yet", "The owner will read", `Published. ${NONE_TOLD}`, "Published to the owner."],
])("B12 F: publishing %s is headed and reported as what it is", async (_label, shown, heading, notHeading, success, notSuccess) => {
  const { toast } = require("sonner");
  serveShown(shown, "draft");
  render(<HorseOwnerUpdates horseId="h1" />);
  await userEvent.click(await screen.findByTestId("update-publish-u1"));
  const box = await screen.findByTestId("update-publish-confirm-u1");
  expect(box).toHaveTextContent(heading);
  expect(box).not.toHaveTextContent(notHeading);
  await userEvent.click(screen.getByTestId("update-publish-confirm-u1-confirm"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(success));
  expect(toast.success).not.toHaveBeenCalledWith(notSuccess);
});
test.each([
  ["an internal note", INTERNAL, "Internal note", "The owner will read", "Approved as an internal note. No owner reads it.", "Approved & published to the owner."],
  ["an owner-facing update (control)", OWNER_FACING, "The owner will read", "Internal note", "Approved & published to the owner.", "Approved as an internal note. No owner reads it."],
  ["an owner-facing update no one reads yet", NO_READERS, "No owner reads this yet", "The owner will read", `Approved & published. ${NONE_TOLD}`, "Approved & published to the owner."],
])("B12 F: approving %s is headed and reported as what it is", async (_label, shown, heading, notHeading, success, notSuccess) => {
  const { toast } = require("sonner");
  serveShown(shown, "pending_review");
  render(<MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("review-approve-u1"));
  const box = await screen.findByTestId("review-approve-confirm-u1");
  expect(box).toHaveTextContent(heading);
  expect(box).not.toHaveTextContent(notHeading);
  await userEvent.click(screen.getByTestId("review-approve-confirm-u1-confirm"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(success));
  expect(toast.success).not.toHaveBeenCalledWith(notSuccess);
});

// #1888, the independent review of the successor (B12 review D, its ordering): two reloads of one screen's list can
// answer out of order. Only the latest reload's answer is applied, so an older one answering last never puts back a
// row a newer one refreshed, and the confirmation that row allowed stays shown.
test.each(["draft", "pending_review"])("B12 D: an older %s list reload answering last keeps the current confirmation", async (status) => {
  const rows = (u1, u2) => [{ ...DRAFT, status, author_user_id: "tr", updated_at: u1 },
    { ...OTHER, status, author_user_id: "tr", updated_at: u2 }];
  let held;
  let lists = 0;
  api.get.mockImplementation((url) => {
    if (url.startsWith("/owner-updates/u1/publication-preview")) return Promise.resolve({ data: { ...SHOWN, reviewed_version: "v4" } });
    if (url.startsWith("/owner-updates/u2/publication-preview")) return Promise.resolve({ data: SHOWN_OTHER });   // v9
    if (url.startsWith("/owner-updates")) {
      lists += 1;
      if (lists === 2) return new Promise((resolve) => { held = () => resolve({ data: rows("v3", "v9") }); });
      return Promise.resolve({ data: lists === 1 ? rows("v3", "v8") : rows("v4", "v9") });
    }
    return Promise.resolve({ data: [] });
  });
  const open = status === "draft" ? "update-publish" : "review-approve";
  const confirm = status === "draft" ? "update-publish-confirm" : "review-approve-confirm";
  render(status === "draft" ? <HorseOwnerUpdates horseId="h1" /> : <MemoryRouter><ReviewQueue /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId(`${open}-u2`));   // u2 is v8 on screen, its preview v9: a reload, held back
  await waitFor(() => expect(held).toBeDefined());
  await userEvent.click(screen.getByTestId(`${open}-u1`));          // u1 is v3 on screen, its preview v4: a newer reload
  expect(await screen.findByTestId(`${confirm}-u1-copy`)).toHaveTextContent(SHOWN.body);
  await act(async () => held());                                     // the older reload answers last, with u1 still v3
  expect(screen.getByTestId(`${confirm}-u1-copy`)).toHaveTextContent(SHOWN.body);
});
