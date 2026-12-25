// FF-39-R001/R002: the ledger access panel keeps one private copy for its share, end, extend and removal forms.
// Recording one of them leaves nothing of what it sent, and never takes what is typed in the others.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import { api } from "../lib/api";
import { emptyStore, kept, settle } from "../testSupport/keptDraftStore";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("../lib/protectedDraftJournal", () => require("../testSupport/keptDraftStore").journal);

const left = jest.fn();
function Leave() { const { requestLeave } = useInputRecovery(); return <button onClick={() => requestLeave(async () => { left(); return true; })}>Leave</button>; }
const show = () => render(<MemoryRouter><InputRecoveryProvider><HorseLedgerAccessPanel horseId="h1" /><Leave /></InputRecoveryProvider></MemoryRouter>);
const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const press = async (id) => { await waitFor(() => expect(screen.getByTestId(id)).toBeEnabled()); fireEvent.click(screen.getByTestId(id)); };
const recorded = async () => { await waitFor(() => expect(api.post.mock.calls.filter(([path]) => path.startsWith("/editor-commands/"))).toHaveLength(1)); await settle(); };
const leave = async () => { fireEvent.click(screen.getByText("Leave")); await settle(); return Boolean(screen.queryByRole("alertdialog")); };
const share = async () => { type("ledger-grant-target", "vet-1"); type("ledger-grant-purpose", "Pre-purchase exam"); await press("ledger-grant-review"); await press("ledger-grant-submit"); await recorded(); };

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  emptyStore(); left.mockReset();
  api.get.mockReset().mockImplementation(async (path) => ({ data: path.startsWith("/editor-sources/") ? { source_version: "source-1" }
    : { items: [{ id: "g1", status: "active", category: "provider", grantee_name: "Pat", granted_by_me: true }], viewer_role: "owner", owner_controls: true, people_shown: true,
        listing: "not_listed", categories: [{ key: "provider", label: "Provider", allowed_now: true, grantee_roles: ["veterinarian"] }], redactions: [] } }));
  api.post.mockReset().mockImplementation(async (path, body) => (path.endsWith("/ledger-access/review")
    ? { data: { recipient: { user_id: "vet-1", full_name: "Vic", has_account: true }, category: "provider", purpose: "Pre-purchase exam", redactions: [], redacted_fields: [], limitations: [], projection: { sections: {} }, projection_version: "v1" } }
    : { data: { state: "completed", adapter: "care_editor_access_ledger", action: path.split("/").pop(), request_id: body.request_id, result: { status: "active" } } }));
});

test("ending access leaves no draft, and leaving asks nothing", async () => {
  show(); await press("ledger-grant-revoke-g1"); type("ledger-revoke-reason", "Exam finished"); await press("ledger-revoke-confirm"); await recorded();
  expect([...kept.values()].join()).not.toContain("Exam finished");
  expect(await leave()).toBe(false); expect(left).toHaveBeenCalledTimes(1);
});

test("a recorded share leaves no draft when nothing else is typed", async () => {
  show(); await press("ledger-grant-open"); await share();
  expect(kept.size).toBe(0);
  expect(await leave()).toBe(false);
});

test("a recorded share keeps the reason typed for ending someone else's access", async () => {
  const view = show(); await press("ledger-grant-open"); await press("ledger-grant-revoke-g1"); type("ledger-revoke-reason", "Exam finished");
  await share();
  expect(screen.getByTestId("ledger-revoke-reason")).toHaveValue("Exam finished");
  expect(await leave()).toBe(true);
  view.unmount(); show(); await settle();
  expect(await screen.findByTestId("ledger-revoke-reason")).toHaveValue("Exam finished");
  expect([...kept.values()].join()).not.toContain("Pre-purchase exam");
});

test("a row opened while a share is on its way stays open once the share is recorded", async () => {
  let answer; const held = new Promise((resolve) => { answer = resolve; });
  const reply = api.post.getMockImplementation();
  api.post.mockImplementation((path, body) => (path.endsWith("/create") ? held.then(() => reply(path, body)) : reply(path, body)));
  show(); await press("ledger-grant-open");
  type("ledger-grant-target", "vet-1"); type("ledger-grant-purpose", "Pre-purchase exam");
  await press("ledger-grant-review"); await press("ledger-grant-submit");
  await waitFor(() => expect(api.post.mock.calls.some(([path]) => path.endsWith("/create"))).toBe(true));
  fireEvent.click(screen.getByTestId("ledger-grant-revoke-g1"));
  expect(screen.getByTestId("ledger-revoke-reason")).toBeInTheDocument();
  answer(); await settle();
  await waitFor(() => expect(screen.queryByTestId("ledger-grant-target")).toBeNull());   // the share was recorded and its form closed
  expect(screen.getByTestId("ledger-revoke-reason")).toBeInTheDocument();
});
