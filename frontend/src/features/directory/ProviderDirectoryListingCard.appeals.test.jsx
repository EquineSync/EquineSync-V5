// FF-27-R011: the provider's one written appeal of a restriction, on their listing card, against the shapes
// GET /service-provider/directory/listing and POST /service-provider/directory/listing/appeal return
// (core/provider_directory.py own() and _appellant_view(), appeal_restriction()). Refusal texts are the server's own.
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import ProviderDirectoryListingCard from "./ProviderDirectoryListingCard";
import { api } from "../../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
const mockContext = { capture: () => () => true, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const ROUTE = "/service-provider/directory/listing";
const APPEAL = `${ROUTE}/appeal`;
const version = { id: "plv_1", listing_id: "pls_1", provider_user_id: "p1", number: 1, status: "published",
  fields: { display_name: { value: "Avery Equine Vet", public: true } }, created_at: "2026-12-01T10:00:00+00:00",
  updated_at: "2026-12-01T10:00:00+00:00", submitted_at: "2026-12-01T10:00:00+00:00", decision: null };
// Restrictions as own() returns them since FF-27-R011: by position, each with its appeal (null until one is sent).
const active = (appeal = null) => ({ state: "active", notice: "Your listing names a license we could not match.",
  at: "2026-12-04T10:00:00+00:00", lifted_at: null, index: 0, appeal });
const lifted = (appeal = null) => ({ ...active(appeal), state: "lifted", lifted_at: "2026-12-09T10:00:00+00:00" });
const answer = (restrictions, state = "restricted") => ({ data: { listing: { id: "pls_1", category: "vet", state, published_version_id: "plv_1",
  public_fields: { display_name: "Avery Equine Vet" }, withdrawn: false, restrictions }, versions: [version] } });
const sent = (over = {}) => ({ id: "pda_1", status: "waiting", text: "My licence was renewed on 1 December.", sent_at: "2026-12-05T09:00:00+00:00", decision: null, ...over });
const show = () => render(<ProviderDirectoryListingCard />);
const reads = () => api.get.mock.calls.filter(([url]) => url === ROUTE).length;

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue(answer([active()]));
});

test("a restriction in force with no appeal offers one, with the rule said before anything is sent", async () => {
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  const form = screen.getByTestId("provider-directory-appeal-form");
  expect(form).toHaveTextContent(
    "You can appeal this restriction once, in writing. A platform admin who didn't restrict your listing decides it. A version that wasn't published isn't appealed: change your draft and send it again.");
  expect(within(form).getByRole("button", { name: "Send Appeal" })).toBeDisabled();
  fireEvent.change(within(form).getByLabelText("Your appeal"), { target: { value: "   " } });
  expect(within(form).getByRole("button", { name: "Send Appeal" })).toBeDisabled();   // words are needed
});

test("sending the appeal posts its words, says who decides, and reads the listing again", async () => {
  api.post.mockResolvedValue({ data: sent() });
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "  My licence was renewed on 1 December.  " } });
  const before = reads();
  api.get.mockResolvedValue(answer([active(sent())]));
  fireEvent.click(screen.getByTestId("provider-directory-appeal-form-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(APPEAL, { text: "My licence was renewed on 1 December." }, mockConfig));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Appeal sent. A platform admin who didn't restrict your listing decides it."));
  await waitFor(() => expect(reads()).toBe(before + 1));
  const status = await screen.findByTestId("provider-directory-appeal-0");
  expect(status).toHaveTextContent("Your appeal, sent date:2026-12-05T09:00:00+00:00");
  expect(status).toHaveTextContent("Waiting for a decision");
  expect(screen.queryByTestId("provider-directory-appeal-open")).toBeNull();   // one appeal per restriction
});

test.each([
  ["waiting", active(sent()), "Waiting for a decision", "A platform admin who didn't restrict your listing decides your appeal. Their decision and its reason show here."],
  ["upheld", active(sent({ status: "upheld", decision: { outcome: "uphold", reason: "The record still shows it lapsed.", at: "2026-12-07T10:00:00+00:00" } })),
    "First decision kept", "Your listing stays restricted."],
  ["overturned", lifted(sent({ status: "overturned", decision: { outcome: "overturn", reason: "The renewal is on file.", at: "2026-12-09T10:00:00+00:00" } })),
    "First decision changed", "The restriction was lifted."],
  ["closed", lifted(sent({ status: "closed" })), "Closed", "The restriction was lifted before your appeal was decided, so there was nothing left to decide."],
])("an appeal %s shows its status and what it means, never who decided", async (status, row, pill, words) => {
  api.get.mockResolvedValue(answer([row], row.state === "active" ? "restricted" : "listed"));
  show();
  const shown = await screen.findByTestId("provider-directory-appeal-0");
  expect(shown).toHaveTextContent(pill);
  expect(shown).toHaveTextContent(words);
  expect(shown).toHaveTextContent("My licence was renewed on 1 December.");
  expect(screen.queryByTestId("provider-directory-appeal-open")).toBeNull();
  expect(shown).not.toHaveTextContent(/admin-\d|account/);
});

test("a decided appeal shows the decider's reason and the day", async () => {
  api.get.mockResolvedValue(answer([active(sent({ status: "upheld", decision: { outcome: "uphold", reason: "The record still shows it lapsed.", at: "2026-12-07T10:00:00+00:00" } }))]));
  show();
  expect(await screen.findByTestId("provider-directory-appeal-0-reason")).toHaveTextContent(
    "Why (decided date:2026-12-07T10:00:00+00:00): The record still shows it lapsed.");
});

test("a lifted restriction, and a server that sends no appeal, offer no appeal", async () => {
  for (const rows of [[lifted()], [{ state: "active", notice: "Old server", at: "2026-12-04T10:00:00+00:00", lifted_at: null }]]) {
    api.get.mockResolvedValue(answer(rows, rows[0].state === "active" ? "restricted" : "listed"));
    const { unmount } = show();
    await screen.findByTestId("provider-directory-restriction-0");
    expect(screen.queryByTestId("provider-directory-appeal-open")).toBeNull();
    expect(screen.getByTestId("provider-directory-listing")).not.toHaveTextContent(/appeal/i);
    unmount();
  }
});

test("only the restriction in force is appealed: an earlier, lifted one shows no button", async () => {
  api.get.mockResolvedValue(answer([lifted(), { ...active(), index: 1 }]));
  show();
  await screen.findByTestId("provider-directory-restriction-1");
  const button = screen.getByTestId("provider-directory-appeal-open");
  expect(within(screen.getByTestId("provider-directory-restriction-1")).getByRole("button", { name: "Appeal Restriction" })).toBe(button);
  expect(within(screen.getByTestId("provider-directory-restriction-0")).queryByRole("button")).toBeNull();
});

test.each([
  ["You've already appealed this restriction. Each restriction is appealed once."],
  ["Your listing isn't restricted, so there's nothing to appeal."],
])("a refused appeal (409: %s) reads the listing again and says so", async (detail) => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Renewed." } });
  const before = reads();
  fireEvent.click(screen.getByTestId("provider-directory-appeal-form-send"));
  expect(await screen.findByTestId("provider-directory-appeal-notice")).toHaveTextContent(
    `${detail} Your listing was read again; this is where it stands now.`);
  expect(reads()).toBe(before + 1);
  expect(toast.success).not.toHaveBeenCalled();
});

test("a refused appeal whose re-read fails says what is shown may be out of date", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "You've already appealed this restriction. Each restriction is appealed once." } } });
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Renewed." } });
  api.get.mockRejectedValueOnce({ response: { status: 503, data: {} } });
  fireEvent.click(screen.getByTestId("provider-directory-appeal-form-send"));
  expect(await screen.findByTestId("provider-directory-appeal-notice")).toHaveTextContent(
    "You've already appealed this restriction. Each restriction is appealed once. Your listing could not be read again, so what is shown may be out of date.");
});

test("a blank appeal refused by the server keeps the form and what was typed", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "Write your appeal: what you'd like a platform admin to know." } } });
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "x" } });
  fireEvent.click(screen.getByTestId("provider-directory-appeal-form-send"));
  expect(await screen.findByTestId("provider-directory-appeal-form-notice")).toHaveTextContent("Write your appeal: what you'd like a platform admin to know.");
  expect(screen.getByLabelText("Your appeal")).toHaveValue("x");
});

test("with the directory switched off meanwhile, the card goes and nothing more is sent", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "Not found" } } });
  show();
  fireEvent.click(await screen.findByTestId("provider-directory-appeal-open"));
  fireEvent.change(screen.getByLabelText("Your appeal"), { target: { value: "Renewed." } });
  fireEvent.click(screen.getByTestId("provider-directory-appeal-form-send"));
  await waitFor(() => expect(screen.queryByTestId("provider-directory-listing")).toBeNull());
  expect(api.post).toHaveBeenCalledTimes(1);
});
