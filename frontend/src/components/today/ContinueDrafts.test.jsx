import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import ContinueDrafts, { SHORT_LIST } from "./ContinueDrafts";
import { api } from "../../lib/api";
import { registerRecoveryLifecycle } from "../../lib/recoveryLifecycle";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "self", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: jest.fn() }));

const draft = (id, adapter, updated_at, extra = {}) => ({ draft_id: id, adapter, state: "active", revision: 1, updated_at, ...extra });
const answer = (items, next_after = null) => ({ data: { items, next_after } });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

// CRA's Jest resets mock implementations before each test, so they are set here and not in the jest.mock factories.
beforeEach(() => { registerRecoveryLifecycle.mockReturnValue(jest.fn()); api.get.mockResolvedValue(answer([])); });

const Where = () => { const location = useLocation(); return <p data-testid="where">{location.pathname}{location.hash}|{JSON.stringify(location.state)}</p>; };
const mount = () => render(<MemoryRouter initialEntries={["/today"]}>
  <Routes><Route path="/today" element={<ContinueDrafts />} /><Route path="*" element={<Where />} /></Routes>
</MemoryRouter>);

test("it reads the drafts Private Drafts lists: this person's active drafts for this barn", async () => {
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith("/recovery-drafts/catalogue", { _expectedUser: "self", _expectedBarn: "barn", params: { state: "active" } });
});

test("one line per open draft, newest first, each named as on Private Drafts and linking back to its form", async () => {
  api.get.mockResolvedValue(answer([
    draft("a", "support_ticket", "2026-12-26T09:00:00Z"),
    draft("b", "care_editor_horse_move", "2026-12-27T08:00:00Z"),
  ]));
  mount();
  expect(await screen.findByRole("heading", { name: "Continue Where You Left Off" })).toBeInTheDocument();
  const links = screen.getAllByRole("link");
  expect(links.map((link) => link.textContent)).toEqual(["care editor horse move", "support ticket"]);
  expect(links.map((link) => link.getAttribute("href"))).toEqual(["/horse-moves", "/support"]);
  expect(screen.getAllByText(/^Last saved:/)).toHaveLength(2);
  // Opening a line goes to the form, where its editor takes the draft back.
  await userEvent.click(links[0]);
  expect(screen.getByTestId("where")).toHaveTextContent("/horse-moves|");
});

test("a paperwork renewal draft of this barn carries its id to the form, as Private Drafts' link does", async () => {
  api.get.mockResolvedValue(answer([draft("p", "paperwork_renewal", "2026-12-27T08:00:00Z", { subject_id: "barn" })]));
  mount();
  await userEvent.click(await screen.findByRole("link", { name: "paperwork renewal" }));
  expect(screen.getByTestId("where")).toHaveTextContent('/settings#paperwork-renewal|{"paperworkDraft":{"id":"p","actor":"self","barn":"barn"}}');
});

test("a draft with no form to reopen it, a read-only copy or a discarded draft gets no line", async () => {
  api.get.mockResolvedValue(answer([
    draft("keep", "support_ticket", "2026-12-27T08:00:00Z"),
    draft("no-form", "not_a_known_form", "2026-12-27T09:00:00Z"),
    draft("read-only", "ai_review", "2026-12-27T10:00:00Z", { read_only: true }),
    draft("gone", "support_ticket", "2026-12-27T11:00:00Z", { state: "discarded" }),
  ]));
  mount();
  await screen.findByRole("heading", { name: "Continue Where You Left Off" });
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
  expect(screen.getByTestId("continue-draft-keep")).toBeInTheDocument();
});

test("the list is short: at most five lines, then a link to Private Drafts for the rest", async () => {
  api.get.mockResolvedValue(answer(Array.from({ length: SHORT_LIST + 2 }, (_, i) =>
    draft(`d${i}`, "support_ticket", `2026-12-${String(10 + i).padStart(2, "0")}T08:00:00Z`))));
  mount();
  await screen.findByRole("heading", { name: "Continue Where You Left Off" });
  expect(SHORT_LIST).toBe(5);
  expect(screen.getAllByRole("listitem")).toHaveLength(5);
  expect(screen.getByTestId("continue-draft-d6")).toBeInTheDocument();
  expect(screen.queryByTestId("continue-draft-d1")).toBeNull();
  expect(screen.getByRole("link", { name: "Private Drafts" })).toHaveAttribute("href", "/account/private-drafts");
});

test("a further page of drafts also links to Private Drafts; a list that fits does not", async () => {
  api.get.mockResolvedValueOnce(answer([draft("a", "support_ticket", "2026-12-27T08:00:00Z")], "a"));
  const { unmount } = mount();
  expect(await screen.findByRole("link", { name: "Private Drafts" })).toBeInTheDocument();
  unmount();
  api.get.mockResolvedValueOnce(answer([draft("a", "support_ticket", "2026-12-27T08:00:00Z")]));
  mount();
  await screen.findByRole("heading", { name: "Continue Where You Left Off" });
  expect(screen.queryByRole("link", { name: "Private Drafts" })).toBeNull();
});

test("no open drafts, or a read that fails, shows nothing at all", async () => {
  const { container, unmount } = mount();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 503 } });
  const second = mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => {});
  expect(second.container).toBeEmptyDOMElement();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("signing out or locking clears the list, and an answer that arrives later is not shown", async () => {
  api.get.mockResolvedValueOnce(answer([draft("a", "support_ticket", "2026-12-27T08:00:00Z")]));
  const { unmount } = mount();
  await screen.findByRole("heading", { name: "Continue Where You Left Off" });
  await act(async () => { await registerRecoveryLifecycle.mock.calls[0][0].seal(); });
  expect(screen.queryByRole("heading", { name: "Continue Where You Left Off" })).toBeNull();
  unmount();

  const pending = deferred();
  api.get.mockImplementationOnce(() => pending.promise);
  mount();
  const seal = registerRecoveryLifecycle.mock.calls[registerRecoveryLifecycle.mock.calls.length - 1][0].seal;
  await act(async () => { await seal(); pending.resolve(answer([draft("late", "support_ticket", "2026-12-27T08:00:00Z")])); });
  expect(screen.queryByTestId("continue-draft-late")).toBeNull();
});
