import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import OwnerCareLedger from "./OwnerCareLedger";
import { api } from "../lib/api";

let mockPerson;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockPerson }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));

const horseId = "juniper";
const updatesPath = "/horses/juniper/training-updates";
const ledger = { horse_id: horseId, summary_cards: [], visible_sections: { identity: { name: "Juniper" } }, training_summary: {}, recent_owner_requests: [] };
const shared = { id: "tou_1", work_id: "session1", horse_id: horseId, date: "2026-10-12", text: "Back to trot today.",
  revision: 1, cadence: "weekly", changed_since_shared: false, corrected: false,
  delivery: { state: "published", visible_in_app: true, notice: "not_sent" } };
const page = (role = "horse_owner", training = true) => {
  mockPerson = { id: "viewer", role, barn_id: "barn" };
  return render(<MemoryRouter initialEntries={[training ? "/my-horses/training/juniper" : "/owner/horses/juniper"]}>
    <Routes>
      <Route path="/my-horses/training/:horseId" element={<OwnerCareLedger purpose="training" />} />
      <Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} />
    </Routes>
  </MemoryRouter>);
};
const listed = (...items) => ({ data: { horse_id: horseId, items } });
const denied = status => ({ response: { status, data: { detail: "Private reason" } } });
let updates;
beforeEach(() => {
  updates = jest.fn();
  api.get.mockReset().mockImplementation(path => {
    if (path === updatesPath) return updates();
    if (path === "/horse-ledger/juniper/owner-summary") return Promise.resolve({ data: ledger });
    return Promise.reject(denied(404));
  });
});

test.each([["horse_owner", true], ["rider", false], ["parent", false]])(
  "R006 a %s sees the permitted shared copy on their horse, including the server's child attribution", async (role, training) => {
    const text = role === "parent" ? "For Taylor: Back to trot today." : shared.text;
    updates.mockResolvedValue(listed({ ...shared, text, notes: "Internal session notes" }));
    page(role, training);
    expect(await screen.findByRole("heading", { name: "Training program updates" })).toBeInTheDocument();
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByText("Internal session notes")).toBeNull();
    expect(screen.queryByRole("button", { name: /publish update/i })).toBeNull();
  });

test("R007 a trainer's cadence, routine email options and publication are distinct", async () => {
  updates.mockResolvedValue(listed({ ...shared, corrected: true, revision: 2, changed_since_shared: true,
    delivery: { ...shared.delivery, notice: "per_reader_choice" } }));
  page();
  const region = await screen.findByRole("region", { name: "Training program updates" });
  for (const words of ["Published", "Weekly", "daily digest", "Revision 2", "changed since", shared.date]) expect(region).toHaveTextContent(new RegExp(words, "i"));
  expect(within(region).queryByText(/^(sent|queued|delivered|failed|read by .+)$/i)).toBeNull();
  expect(region).not.toHaveTextContent(/(?:email was|message was|update was) (?:sent|delivered|queued)|chose a daily digest/i);
});
test("R007 only a recorded publication earns its status, and no notice has its own meaning", async () => {
  updates.mockResolvedValue(listed({ ...shared, delivery: { state: null, notice: "not_sent" } }));
  page();
  const region = await screen.findByRole("region", { name: "Training program updates" });
  expect(region).toHaveTextContent("Publication status unavailable");
  expect(region).toHaveTextContent("No notice was sent");
  expect(region).not.toHaveTextContent(/\bpublished\b/i);
});
test("loading, then a confirmed empty read says there are no program updates", async () => {
  let finish;
  updates.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  page();
  expect(await screen.findByText("Loading training program updates…")).toBeInTheDocument();
  await act(async () => finish(listed()));
  expect(await screen.findByText("No training program updates have been shared here.")).toBeInTheDocument();
});
test.each([["wrong horse", { data: { horse_id: "other", items: [shared] } }], ["missing collection", { data: { horse_id: horseId } }], ["another horse's update", listed({ ...shared, horse_id: "other" })]])(
  "an unconfirmed %s read offers Try again and never counts as empty", async (_reason, reply) => {
    updates.mockResolvedValueOnce(reply).mockResolvedValueOnce(listed(shared));
    page();
    const alert = await screen.findByText("Training program updates could not be loaded.");
    expect(screen.queryByText(/no training program updates/i)).toBeNull();
    expect(screen.queryByText(shared.text)).toBeNull();
    fireEvent.click(within(alert.parentElement).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(shared.text)).toBeInTheDocument();
  });
test("switch off or initial refusal offers no training updates entry to this role", async () => {
  let decline;
  updates.mockImplementation(() => new Promise((_resolve, reject) => { decline = reject; }));
  page();
  await waitFor(() => expect(updates).toHaveBeenCalledTimes(1));
  await act(async () => decline({ response: { status: 404, data: { detail: "Not found" } } }));
  expect(screen.queryByRole("region", { name: "Training program updates" })).toBeNull();
  expect(screen.queryByText(/private reason|no training program updates/i)).toBeNull();
});
test.each([401, 403, 404, 503])("a fresh %i answer clears previously shared text and distinguishes expiry, refusal and failure", async status => {
  updates.mockResolvedValueOnce(listed(shared)).mockRejectedValueOnce(denied(status));
  page();
  await screen.findByText(shared.text);
  const region = screen.getByRole("region", { name: "Training program updates" });
  fireEvent.click(within(region).getByRole("button", { name: "Refresh updates" }));
  if (status === 401) expect(await screen.findByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
  else if (status === 503) expect(await screen.findByText("Training program updates could not be loaded.")).toBeInTheDocument();
  else expect(await screen.findByText("These updates are unavailable.")).toBeInTheDocument();
  expect(screen.queryByText(shared.text)).toBeNull();
  expect(screen.queryByText(/private reason|no training program updates/i)).toBeNull();
});
test("R006 a staff history returned on an owner's route cannot expose a previous recipient's update", async () => {
  let finish;
  updates.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  page();
  await waitFor(() => expect(updates).toHaveBeenCalledTimes(1));
  await act(async () => finish(listed({ ...shared, audience_user_ids: ["previous-owner"], published_by_user_id: "staff", preview_version: "digest" })));
  expect(screen.queryByText(shared.text)).toBeNull();
  expect(screen.queryByRole("region", { name: "Training program updates" })).toBeNull();
});

test("R006 the full family ledger requests the published family projection under its active identity", async () => {
  updates.mockResolvedValue(listed(shared));
  page("rider", false);
  expect(await screen.findByText(shared.text)).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(updatesPath, expect.objectContaining({
    _expectedUser: "viewer", _expectedBarn: "barn", params: expect.objectContaining({ view: "family" }),
  }));
});

test.each([["Refresh training notes", true], ["Refresh care", false]])(
  "R006 %s refreshes the mounted family publication read for this horse and actor", async (action, purpose) => {
    const corrected = { ...shared, id: "tou_2", text: "Today we practised turns.", revision: 2, corrected: true };
    updates.mockResolvedValueOnce(listed(shared)).mockResolvedValueOnce(listed(corrected)).mockResolvedValueOnce(listed());
    page("horse_owner", purpose);
    expect(await screen.findByText(shared.text)).toBeVisible();
    expect(updates).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: action }));
    await waitFor(() => expect(updates).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(corrected.text)).toBeVisible();
    expect(screen.queryByText(shared.text)).toBeNull();
    if (purpose) expect(screen.getByText(/No shared training logs, lesson summaries or plan summaries/)).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Refresh updates" }));
    expect(await screen.findByText("No training program updates have been shared here.")).toBeVisible();
    const scoped = expect.objectContaining({ _expectedUser: "viewer", _expectedBarn: "barn" });
    const readsOf = path => api.get.mock.calls.filter(([url]) => url === path);
    expect(readsOf("/horse-ledger/juniper/owner-summary")).toEqual(Array(2).fill(["/horse-ledger/juniper/owner-summary", scoped]));
    expect(readsOf(updatesPath)).toEqual(Array(3).fill([updatesPath, expect.objectContaining({
      _expectedUser: "viewer", _expectedBarn: "barn", params: { view: "family" },
    })]));
  });
