// FF-28-R001 PR 1 (COMMS_FEATURES=messages_navigation): Messages' Drafts view lists the reader's message drafts (a new
// message, or a reply in a conversation) from their private drafts, each opening where it is written. Other kinds of
// private draft stay on the all-drafts page. With the switch off, /messaging/drafts goes to /messaging.
import React from "react";
import fs from "fs";
import path from "path";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import MessageDrafts from "./MessageDrafts";
import { resetMessageViews } from "../lib/messageViews";
import { api, fmtDateTime } from "../lib/api";
// What the real catalogue answered for a saved message draft: backend/tests/test_ff28_r001_messages_views.py keeps it
// true. Its `can_restore` is false: that flag is about restoring a discarded draft, not opening an active one.
import served from "./__fixtures__/message_drafts_catalogue.json";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/loginReturn", () => ({ ...jest.requireActual("../lib/loginReturn"), redirectToLoginAfterExpiry: jest.fn() }));

const VIEWS = "/messages/views";
const CATALOGUE = "/recovery-drafts/catalogue";
const SAVED = served.items[0].updated_at;
const draft = (id, adapter, extra = {}) => ({ ...served.items[0], draft_id: id, adapter, ...extra });
let views, pages;
beforeEach(() => {
  jest.clearAllMocks();
  resetMessageViews();
  mockUser = { id: "u_owner", role: "horse_owner", barn_id: "barn_a" };
  views = () => Promise.resolve({ data: { views: ["all", "drafts"] } });
  pages = { "": { items: [draft("d1", "message_composer"), draft("d2", "participant_reply", { subject_id: "root-7" }),
    draft("d3", "support_ticket")], next_after: null } };
  api.get.mockImplementation((url, config) => {
    if (url === VIEWS) return views();
    if (url === CATALOGUE) {
      const page = pages[config?.params?.after || ""];
      return typeof page === "function" ? page() : Promise.resolve({ data: page });
    }
    return Promise.reject(new Error(`unexpected ${url}`));
  });
});
const show = () => render(<MemoryRouter initialEntries={["/messaging/drafts"]}><Routes>
  <Route path="/messaging/drafts" element={<MessageDrafts />} />
  <Route path="/messaging" element={<p>The inbox</p>} />
</Routes></MemoryRouter>);
const reads = () => api.get.mock.calls.filter(([url]) => url === CATALOGUE);

test("App serves the Drafts view at /messaging/drafts", () => {
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  expect(app).toContain('<Route path="/messaging/drafts" element={<MessageDrafts />} />');
});

test("with the switch off it goes to /messaging, and no draft is read", async () => {
  views = () => Promise.reject({ response: { status: 404 } });
  show();
  expect(await screen.findByText("The inbox")).toBeInTheDocument();
  expect(reads()).toHaveLength(0);
});

test("a new message and a reply are listed, each opening where it is written; other drafts are not", async () => {
  show();
  const list = await screen.findByRole("list", { name: "Message drafts" });
  const rows = within(list).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("New message");
  expect(within(rows[0]).getByRole("link", { name: "Open new message" })).toHaveAttribute("href", "/messaging");
  expect(rows[1]).toHaveTextContent("Reply in a conversation");
  expect(within(rows[1]).getByRole("link", { name: "Open reply" }))
    .toHaveAttribute("href", "/messaging?conversation=root-7");
  expect(rows[0]).toHaveTextContent(`Last saved ${fmtDateTime(SAVED)}`);
  expect(screen.queryByText(/support/i)).not.toBeInTheDocument();
  expect(reads()[0][1]).toEqual(expect.objectContaining({ params: { state: "active" } }));
});

test("every page of drafts is read", async () => {
  pages = { "": { items: [draft("d1", "ai_review")], next_after: "d1" },
    d1: { items: [draft("d9", "participant_reply", { subject_id: "root-9" })], next_after: null } };
  show();
  expect(await screen.findByRole("link", { name: "Open reply" })).toHaveAttribute("href", "/messaging?conversation=root-9");
  expect(reads()).toHaveLength(2);
  expect(reads()[1][1]).toEqual(expect.objectContaining({ params: { state: "active", after: "d1" } }));
});

test("every active message draft offers Open, as the catalogue lists it", async () => {
  expect(served.items[0].can_restore).toBe(false);
  pages[""].items = [draft("d1", "message_composer")];
  show();
  const row = await screen.findByRole("listitem");
  expect(within(row).getByRole("link", { name: "Open new message" })).toHaveAttribute("href", "/messaging");
  expect(row).not.toHaveTextContent("can no longer");
});

test("more drafts than it reads says so, never a short list, and links to every private draft", async () => {
  pages = {};
  for (let page = 0; page < 20; page += 1) {
    pages[page ? `p${page}` : ""] = { items: [draft(`d${page}`, "ai_review")], next_after: `p${page + 1}` };
  }
  pages[""].items.push(draft("dm", "message_composer"));   // read, but never shown as if it were the whole list
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("You have more private drafts than this page can read.");
  expect(screen.queryByText("You have no message drafts.")).toBeNull();
  expect(screen.queryByRole("link", { name: "Open new message" })).toBeNull();
  expect(screen.getByRole("link", { name: "All your private drafts" })).toHaveAttribute("href", "/account/private-drafts");
  expect(reads()).toHaveLength(20);
});

test("a failed check of the views says so, with Retry, rather than leaving the page", async () => {
  views = () => Promise.reject({ response: { status: 500 } });
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("Messages couldn't be checked.");
  expect(screen.queryByText("The inbox")).toBeNull();
  views = () => Promise.resolve({ data: { views: ["all", "drafts"] } });
  expect(screen.getByRole("button", { name: "Retry" }).className).toEqual(expect.stringMatching(/min-h-\[44px\].*min-w-\[44px\]/));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("link", { name: "Open new message" })).toBeInTheDocument();
});

test("with no message drafts it says so, and links to every private draft", async () => {
  pages[""].items = [draft("d3", "support_ticket")];
  show();
  expect(await screen.findByText("You have no message drafts.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "All your private drafts" })).toHaveAttribute("href", "/account/private-drafts");
});

test("a failed read says so, never no drafts, and Retry reads again", async () => {
  let fail = true;
  pages[""] = () => (fail ? Promise.reject({ response: { status: 500 } })
    : Promise.resolve({ data: { items: [draft("d1", "message_composer")], next_after: null } }));
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("Your message drafts couldn't be loaded.");
  expect(screen.queryByText("You have no message drafts.")).toBeNull();
  fail = false;
  expect(screen.getByRole("button", { name: "Retry" }).className).toEqual(expect.stringMatching(/min-h-\[44px\].*min-w-\[44px\]/));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("link", { name: "Open new message" })).toBeInTheDocument();
});

test("a 401 says to sign in again", async () => {
  pages[""] = () => Promise.reject({ response: { status: 401 } });
  show();
  expect(await screen.findByTestId("message-drafts-read-signed-out")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("while it reads, it says so", async () => {
  pages[""] = () => new Promise(() => {});
  show();
  expect(await screen.findByText("Checking for message drafts…")).toBeInTheDocument();
});

test("a change of account without a reload clears the list and reads nothing more", async () => {
  const { rerender } = show();
  await screen.findByRole("link", { name: "Open new message" });
  mockUser = { id: "u_other", role: "horse_owner", barn_id: "barn_a" };
  await act(async () => {
    rerender(<MemoryRouter initialEntries={["/messaging/drafts"]}><Routes>
      <Route path="/messaging/drafts" element={<MessageDrafts />} />
      <Route path="/messaging" element={<p>The inbox</p>} />
    </Routes></MemoryRouter>);
  });
  await waitFor(() => expect(screen.queryByRole("link", { name: "Open new message" })).toBeNull());
  expect(screen.getByRole("status")).toHaveTextContent("Your account changed. Open Messages again to see its drafts.");
  expect(reads()).toHaveLength(1);
});

test("leaving the page stops reading the catalogue's pages", async () => {
  let release;
  pages = { "": () => new Promise((resolve) => { release = () => resolve({ data: { items: [], next_after: "p1" } }); }),
    p1: { items: [], next_after: null } };
  const { unmount } = show();
  await waitFor(() => expect(reads()).toHaveLength(1));
  unmount();
  await act(async () => { release(); await new Promise((r) => setTimeout(r, 5)); });
  expect(reads()).toHaveLength(1);
});

test("once the views are known, coming back to the window neither checks again nor reads the drafts again", async () => {
  show();
  await screen.findByRole("link", { name: "Open new message" });
  await act(async () => { window.dispatchEvent(new Event("focus")); await new Promise((r) => setTimeout(r, 5)); });
  expect(screen.getByRole("link", { name: "Open new message" })).toBeInTheDocument();
  expect(screen.queryByText("Checking…")).toBeNull();
  expect(reads()).toHaveLength(1);
});

test("no text uses the colours that fail contrast", async () => {
  const { container } = show();
  await screen.findByRole("link", { name: "Open new message" });
  expect(container.innerHTML).not.toMatch(/text-equine-platinum|inkSoft/);
});
