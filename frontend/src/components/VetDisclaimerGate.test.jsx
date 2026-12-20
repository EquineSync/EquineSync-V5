// #1588: the Authorization Record shows only after its disclaimer is agreed. The server says which text is due; the
// pop-up shows all of it and needs the box before Agree. It opens from Read and Agree and has Close; with `auto` on it
// opens by itself and can't be dismissed (the other way out is leaving the page).
import React from "react";
const mockExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  read: require("../lib/api").api.get, disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {}, capture: () => () => true,
  guardLeave: (action) => action(), execute: mockExecute,
}) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (s) => s, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { role: "groom" } }) }));

import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { api } from "../lib/api";
import VetDisclaimerGate, { DISCLAIMER_BOX, DISCLAIMER_CHANGED, DISCLAIMER_HIDDEN, DISCLAIMER_NOT_SAVED, DISCLAIMER_OPEN,
  DISCLAIMER_TITLE, DISCLAIMER_UNLOADED, leavePage } from "./VetDisclaimerGate";
import EmergencyVetAuthorizationCard from "./EmergencyVetAuthorizationCard";
import IncidentDetail from "./IncidentDetail";

const STATUS = "/emergency-authorization/disclaimer";
const FULL = { due: "full", version: "2026-12-17", paragraphs: ["First paragraph of the full text.", "Second paragraph.", "Last paragraph."], text_sha256: "a".repeat(64) };
const SHORT = { due: "short", version: "2026-12-17", paragraphs: ["The short notice."], text_sha256: "b".repeat(64) };
const NONE = { due: null, version: "2026-12-17", paragraphs: [], text_sha256: null };
const RECORD = { horse_id: "h1", can_edit: false, set: true, authorized: true, max_amount: 800, currency: "USD", call_owner_first: true };

// The disclaimer's status by URL; anything else answers with `other`.
const serve = (status, other = {}) => api.get.mockImplementation(async (url) => {
  if (url === STATUS) { if (status instanceof Error) throw status; return { data: status }; }
  return { data: typeof other === "function" ? other(url) : other };
});

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); mockExecute.mockReset(); mockExecute.mockResolvedValue(null); });

const gate = (props = {}) => render(
  <VetDisclaimerGate {...props}><div data-testid="the-record">The owner's instructions</div></VetDisclaimerGate>);

test("the first time, every word of the full text opens over the page and the record stays hidden", async () => {
  serve(FULL);
  gate({ auto: true });
  const dialog = await screen.findByTestId("vet-disclaimer");
  expect(dialog).toHaveAttribute("data-due", "full");
  expect(within(dialog).getByText(DISCLAIMER_TITLE)).toBeInTheDocument();
  expect([...screen.getByTestId("vet-disclaimer-text").querySelectorAll("p")].map((p) => p.textContent)).toEqual(FULL.paragraphs);
  expect(screen.getByTestId("vet-disclaimer-hidden")).toHaveTextContent(DISCLAIMER_HIDDEN);
  expect(screen.queryByTestId("the-record")).toBeNull();
});

test("Agree needs the box, then records the text shown and shows the record", async () => {
  serve(FULL);
  api.post.mockResolvedValue({ data: NONE });
  gate({ auto: true });
  const agree = await screen.findByTestId("vet-disclaimer-agree");
  expect(agree).toBeDisabled();
  fireEvent.click(agree);
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText(DISCLAIMER_BOX));
  expect(agree).toBeEnabled();
  fireEvent.click(agree);
  expect(await screen.findByTestId("the-record")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`${STATUS}/agree`, { kind: "full", version: FULL.version, text_sha256: FULL.text_sha256, agreed: true });
  expect(screen.queryByTestId("vet-disclaimer")).toBeNull();
});

test("the short notice is shown and agreed the same way", async () => {
  serve(SHORT);
  api.post.mockResolvedValue({ data: NONE });
  gate({ auto: true });
  expect(await screen.findByTestId("vet-disclaimer")).toHaveAttribute("data-due", "short");
  expect(screen.getByTestId("vet-disclaimer-text")).toHaveTextContent("The short notice.");
  fireEvent.click(screen.getByTestId("vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("vet-disclaimer-agree"));
  expect(await screen.findByTestId("the-record")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith(`${STATUS}/agree`, expect.objectContaining({ kind: "short", text_sha256: SHORT.text_sha256 }));
});

test("an answer that still has a text due keeps the pop-up open with that text and a cleared box", async () => {
  serve(FULL);
  api.post.mockResolvedValue({ data: SHORT });
  gate({ auto: true });
  fireEvent.click(await screen.findByTestId("vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("vet-disclaimer-agree"));
  await waitFor(() => expect(screen.getByTestId("vet-disclaimer")).toHaveAttribute("data-due", "short"));
  expect(screen.getByTestId("vet-disclaimer-text")).toHaveTextContent("The short notice.");
  expect(screen.getByTestId("vet-disclaimer-box")).not.toBeChecked();
  expect(screen.queryByTestId("the-record")).toBeNull();
});

test("with nothing due the record shows at once and nothing opens", async () => {
  serve(NONE);
  gate();
  expect(await screen.findByTestId("the-record")).toBeInTheDocument();
  expect(screen.queryByTestId("vet-disclaimer")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("Escape doesn't dismiss it; leaving the page is the only other way out, and records nothing", async () => {
  serve(FULL);
  const onLeave = jest.fn();
  gate({ auto: true, onLeave });
  const dialog = await screen.findByTestId("vet-disclaimer");
  fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" });
  expect(screen.getByTestId("vet-disclaimer")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("vet-disclaimer-leave"));
  expect(onLeave).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByTestId("the-record")).toBeNull();
});

test("while the status is still being read, neither the record nor the pop-up shows", async () => {
  api.get.mockImplementation(() => new Promise(() => {}));
  gate();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(STATUS));
  expect(screen.queryByTestId("the-record")).toBeNull();
  expect(screen.queryByTestId("vet-disclaimer")).toBeNull();
});

const leaving = (state) => {
  const saved = window.history.state;
  window.history.replaceState(state, "");
  const back = jest.spyOn(window.history, "back").mockImplementation(() => {});
  const { location } = window;
  delete window.location;
  window.location = { assign: jest.fn() };
  try {
    leavePage();
    return { back: back.mock.calls.length, assigned: window.location.assign.mock.calls };
  } finally {
    window.location = location;
    back.mockRestore();
    window.history.replaceState(saved, "");
  }
};

test("leaving goes back to the page before in this tab", () => {
  expect(leaving({ idx: 2 })).toEqual({ back: 1, assigned: [] });
});

test.each([
  ["a page opened on its own", { idx: 0 }],
  ["a page the router doesn't know", null],
])("leaving %s goes to the start page, however long the tab's history is", (_name, state) => {
  window.history.pushState({}, "", "/somewhere-after");   // history.length > 1, with nothing before this page
  expect(leaving(state)).toEqual({ back: 0, assigned: [["/"]] });
});

test.each([
  ["a failed read", new Error("offline")],
  ["a reply that doesn't say what is due", { version: "2026-12-17" }],
  ["a reply with no text for what is due", { due: "full", version: "2026-12-17", paragraphs: [], text_sha256: "a" }],
])("%s keeps the record hidden and says so, with a way to try again", async (_name, reply) => {
  serve(reply);
  gate();
  expect(await screen.findByTestId("vet-disclaimer-unloaded")).toHaveTextContent(DISCLAIMER_UNLOADED);
  expect(screen.queryByTestId("the-record")).toBeNull();
  serve(NONE);
  fireEvent.click(screen.getByTestId("vet-disclaimer-retry"));
  expect(await screen.findByTestId("the-record")).toBeInTheDocument();
});

test("a text that changed since it was shown is read again, with the box cleared", async () => {
  serve(FULL);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "disclaimer_changed", message: "changed" } } } });
  gate({ auto: true });
  fireEvent.click(await screen.findByTestId("vet-disclaimer-box"));
  serve({ ...FULL, paragraphs: ["The new wording."], text_sha256: "c".repeat(64) });
  fireEvent.click(screen.getByTestId("vet-disclaimer-agree"));
  expect(await screen.findByTestId("vet-disclaimer-error")).toHaveTextContent(DISCLAIMER_CHANGED);
  await waitFor(() => expect(screen.getByTestId("vet-disclaimer-text")).toHaveTextContent("The new wording."));
  expect(screen.getByTestId("vet-disclaimer-box")).not.toBeChecked();
  expect(screen.getByTestId("vet-disclaimer-agree")).toBeDisabled();
  expect(screen.queryByTestId("the-record")).toBeNull();
});

test("an agreement that wasn't recorded leaves the pop-up open and the record hidden", async () => {
  serve(FULL);
  api.post.mockRejectedValue({ request: {}, isAxiosError: true });
  gate({ auto: true });
  fireEvent.click(await screen.findByTestId("vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("vet-disclaimer-agree"));
  expect(await screen.findByTestId("vet-disclaimer-error")).toHaveTextContent(DISCLAIMER_NOT_SAVED);
  expect(screen.getByTestId("vet-disclaimer")).toBeInTheDocument();
  expect(screen.queryByTestId("the-record")).toBeNull();
});

// ------------------------------------------------------------------ on the two pages that show the record

// The owner's horse page: nothing opens over it by itself. The card shows its heading, that the record is hidden, and
// Read and Agree; the rest of the page (Share Passport, Transfer, Horse details) stays in use.
const ownerPage = (onShare) => render(<>
  <button type="button" onClick={onShare}>Share Passport</button>
  <EmergencyVetAuthorizationCard horseId="h1" />
</>);

test("with the full text due, the rest of the owner's page stays in use and the record stays hidden", async () => {
  serve(FULL, RECORD);
  const onShare = jest.fn();
  ownerPage(onShare);
  expect(await screen.findByTestId("emergency-authorization-disclaimer-hidden")).toHaveTextContent(DISCLAIMER_HIDDEN);
  expect(screen.getByTestId("emergency-authorization-gated")).toHaveTextContent("Authorization Record");
  expect(screen.getByTestId("emergency-authorization-disclaimer-open")).toHaveTextContent(DISCLAIMER_OPEN);
  expect(screen.queryByTestId("emergency-authorization-disclaimer")).toBeNull();          // nothing opens by itself
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(document.body.style.pointerEvents).not.toBe("none");                              // a modal would set this
  fireEvent.click(screen.getByRole("button", { name: "Share Passport" }));               // not hidden behind a pop-up
  expect(onShare).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("emergency-authorization-summary")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("on the owner's card, Read and Agree opens the full text, and Agree shows the record", async () => {
  serve(FULL, RECORD);
  api.post.mockResolvedValue({ data: NONE });
  ownerPage(jest.fn());
  fireEvent.click(await screen.findByTestId("emergency-authorization-disclaimer-open"));
  const dialog = await screen.findByTestId("emergency-authorization-disclaimer");
  expect(dialog).toHaveAttribute("data-due", "full");
  expect(within(dialog).queryByTestId("emergency-authorization-disclaimer-leave")).toBeNull();   // Close, not Leave
  fireEvent.click(screen.getByTestId("emergency-authorization-disclaimer-box"));
  fireEvent.click(screen.getByTestId("emergency-authorization-disclaimer-agree"));
  expect(await screen.findByTestId("emergency-authorization-summary")).toHaveTextContent("Authorized up to USD 800");
  expect(screen.queryByTestId("emergency-authorization-disclaimer")).toBeNull();
});

test("on the owner's card, Close keeps the record hidden and records nothing", async () => {
  serve(FULL, RECORD);
  const onShare = jest.fn();
  ownerPage(onShare);
  fireEvent.click(await screen.findByTestId("emergency-authorization-disclaimer-open"));
  const close = await screen.findByTestId("emergency-authorization-disclaimer-close");
  expect(document.body.style.pointerEvents).toBe("none");                                  // open, it covers the page
  fireEvent.click(close);
  await waitFor(() => expect(screen.queryByTestId("emergency-authorization-disclaimer")).toBeNull());
  await waitFor(() => expect(document.body.style.pointerEvents).not.toBe("none"));         // closed, the page is back
  expect(screen.getByTestId("emergency-authorization-disclaimer-hidden")).toBeInTheDocument();
  expect(screen.queryByTestId("emergency-authorization-summary")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Share Passport" }));
  expect(onShare).toHaveBeenCalledTimes(1);
});

test("a card the person can't read opens no disclaimer", async () => {
  serve(FULL);
  api.get.mockImplementation(async (url) => {
    if (url === STATUS) return { data: FULL };
    throw { response: { status: 403 } };
  });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h1/emergency-authorization"));
  expect(screen.queryByTestId("emergency-authorization-disclaimer")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith(STATUS);
});

test("a gate given no `auto` opens nothing by itself: the record's place says it is hidden, with Read and Agree", async () => {
  serve(FULL);
  gate();
  expect(await screen.findByTestId("vet-disclaimer-hidden")).toHaveTextContent(DISCLAIMER_HIDDEN);
  expect(screen.getByText(DISCLAIMER_OPEN)).toBeInTheDocument();
  expect(screen.queryByTestId("vet-disclaimer")).toBeNull();
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(document.body.style.pointerEvents).not.toBe("none");
  expect(screen.queryByTestId("the-record")).toBeNull();
});

test("opened from its button, the pop-up has Close instead of Leave, and closing keeps the record hidden", async () => {
  serve(FULL);
  const onLeave = jest.fn();
  gate({ auto: false, onLeave });
  expect(await screen.findByTestId("vet-disclaimer-hidden")).toHaveTextContent(DISCLAIMER_HIDDEN);
  expect(screen.queryByTestId("vet-disclaimer")).toBeNull();
  fireEvent.click(screen.getByText(DISCLAIMER_OPEN));
  expect(await screen.findByTestId("vet-disclaimer")).toHaveAttribute("data-due", "full");
  expect(screen.queryByTestId("vet-disclaimer-leave")).toBeNull();
  fireEvent.click(screen.getByTestId("vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("vet-disclaimer-close"));
  await waitFor(() => expect(screen.queryByTestId("vet-disclaimer")).toBeNull());
  expect(screen.queryByTestId("the-record")).toBeNull();
  expect(onLeave).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("vet-disclaimer-open"));
  expect(await screen.findByTestId("vet-disclaimer-box")).not.toBeChecked();      // a new opening is a new agreement
});

const INCIDENT = { id: "i1", title: "Colic", status: "open", horse_id: "h1", horse_name: "Comet", escalations: [], evidence: [],
  escalation_levels: ["manager"], emergency_contacts: [{ id: "c1", scope: "barn", person_name: "Dr Vet", relationship: "vet", phone: "555-0200", priority: 1 }] };
const incidentServing = (status, record) => serve(status, (url) => (url.endsWith("/emergency-authorization") ? record : url === "/tasks" ? [] : INCIDENT));

// #1588: the owner's approved vets and the vets never to call are instructions too, so they wait behind the same disclaimer.
const LISTED = { ...RECORD, approved_vets: [{ name: "Dr Ada Hart", practice: null, phone: "555-0100" }], excluded_vets: [{ name: "Dr Bo Kerr", practice: null, phone: null }] };

test("the owner's vet lists stay hidden on the card until the disclaimer is agreed", async () => {
  serve(FULL, LISTED);
  api.post.mockResolvedValue({ data: NONE });
  render(<EmergencyVetAuthorizationCard horseId="h1" />);
  expect(await screen.findByTestId("emergency-authorization-disclaimer-hidden")).toBeInTheDocument();
  expect(screen.queryByTestId("emergency-authorization-disclaimer")).toBeNull();     // nothing opens by itself
  expect(screen.queryByText(/Dr Ada Hart|Dr Bo Kerr/)).toBeNull();
  fireEvent.click(screen.getByTestId("emergency-authorization-disclaimer-open"));
  expect(await screen.findByTestId("emergency-authorization-disclaimer")).toBeInTheDocument();
  expect(screen.queryByText(/Dr Ada Hart|Dr Bo Kerr/)).toBeNull();                    // nor while its text is open
  fireEvent.click(screen.getByTestId("emergency-authorization-disclaimer-box"));
  fireEvent.click(screen.getByTestId("emergency-authorization-disclaimer-agree"));
  expect(await screen.findByTestId("emergency-authorization-approved-list")).toHaveTextContent("Dr Ada Hart · 555-0100");
  expect(screen.getByTestId("emergency-authorization-excluded-list")).toHaveTextContent("Dr Bo Kerr");
});

test("on an incident the vet lists stay hidden with the instructions until the disclaimer is agreed", async () => {
  incidentServing(SHORT, LISTED);
  api.post.mockResolvedValue({ data: NONE });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-vet-disclaimer-hidden")).toBeInTheDocument();
  expect(screen.queryByTestId("incident-approved-vets")).toBeNull();
  expect(screen.queryByTestId("incident-excluded-vets")).toBeNull();
  expect(screen.queryByText(/Dr Ada Hart|Dr Bo Kerr/)).toBeNull();
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-open"));
  fireEvent.click(await screen.findByTestId("incident-vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-agree"));
  expect(await screen.findByTestId("incident-approved-vets")).toHaveTextContent("Approved Vets: Dr Ada Hart · 555-0100");
  expect(screen.getByTestId("incident-excluded-vets")).toHaveTextContent("Excluded Vets, Never Call: Dr Bo Kerr");
});

test("on an incident nothing opens by itself: who to call and escalating stay usable, the instructions open from their button", async () => {
  incidentServing(SHORT, RECORD);
  api.post.mockResolvedValue({ data: NONE });
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-vet-disclaimer-hidden")).toBeInTheDocument();
  expect(screen.queryByTestId("incident-vet-disclaimer")).toBeNull();
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(screen.queryByTestId("incident-vet-authorization")).toBeNull();
  expect(screen.getByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0200");
  fireEvent.click(screen.getByTestId("incident-escalate-submit"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalledWith("escalate", { level: "manager", note: "" }));
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-open"));
  expect(await screen.findByTestId("incident-vet-disclaimer")).toHaveAttribute("data-due", "short");
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-close"));
  await waitFor(() => expect(screen.queryByTestId("incident-vet-disclaimer")).toBeNull());
  expect(screen.queryByTestId("incident-vet-authorization")).toBeNull();
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-open"));
  fireEvent.click(await screen.findByTestId("incident-vet-disclaimer-box"));
  fireEvent.click(screen.getByTestId("incident-vet-disclaimer-agree"));
  expect(await screen.findByTestId("incident-vet-authorization")).toHaveTextContent("Authorized up to USD 800");
  expect(api.post).toHaveBeenCalledWith(`${STATUS}/agree`, expect.objectContaining({ kind: "short" }));
});

test.each([
  ["none on file", { horse_id: "h1", can_edit: false, set: false }, "No emergency authorization on file: reach the owner before the vet treats."],
  ["a lapsed one", { horse_id: "h1", can_edit: false, state: "lapsed", owner_change_confirmed: true, owner_changed_at: "2026-12-01" },
    "The new owner must set their own authorization. Reach the current owner before treatment."],
])("on an incident with no instructions in force (%s) the line is a safety direction and shows without asking", async (_name, record, line) => {
  incidentServing(FULL, record);
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-vet-authorization")).toHaveTextContent(line);
  expect(screen.queryByTestId("incident-vet-disclaimer")).toBeNull();
  expect(screen.queryByTestId("incident-vet-disclaimer-open")).toBeNull();
  expect(screen.queryByTestId("incident-vet-disclaimer-hidden")).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith(STATUS);
});

test("on an incident a failed status read hides the vet instructions and leaves who to call in place", async () => {
  const incident = { id: "i1", title: "Colic", status: "open", horse_id: "h1", horse_name: "Comet", escalations: [], evidence: [],
    escalation_levels: ["manager"], emergency_contacts: [{ id: "c1", scope: "barn", person_name: "Dr Vet", relationship: "vet", phone: "555-0200", priority: 1 }] };
  serve(new Error("offline"), (url) => (url.endsWith("/emergency-authorization") ? RECORD : url === "/tasks" ? [] : incident));
  render(<IncidentDetail incidentId="i1" />);
  expect(await screen.findByTestId("incident-vet-disclaimer-unloaded")).toHaveTextContent(DISCLAIMER_UNLOADED);
  expect(screen.queryByTestId("incident-vet-authorization")).toBeNull();
  expect(screen.queryByTestId("incident-vet-disclaimer")).toBeNull();
  expect(screen.getByTestId("incident-call-c1")).toHaveAttribute("href", "tel:555-0200");
});

// Title Case for the dialog's title and buttons (the lead, 7885326279); its sentences and the disclaimer's own texts
// keep sentence case.
test("the title and the buttons are in Title Case, the sentences are not", async () => {
  expect(DISCLAIMER_TITLE).toBe("Authorization Record Disclaimer");
  expect(DISCLAIMER_OPEN).toBe("Read and Agree");
  expect(DISCLAIMER_HIDDEN).toBe("Agree to the disclaimer to see this Authorization Record.");
  serve(FULL);
  gate({ auto: true, onLeave: jest.fn() });
  await screen.findByTestId("vet-disclaimer");
  expect(screen.getByTestId("vet-disclaimer-leave")).toHaveTextContent(/^Leave This Page$/);
  expect(screen.getByTestId("vet-disclaimer-agree")).toHaveTextContent(/^Agree$/);
});

test("the retry button reads Try Again, and Trying Again… while its read is out", async () => {
  serve(new Error("offline"));
  gate();
  const retry = await screen.findByTestId("vet-disclaimer-retry");
  expect(retry).toHaveTextContent(/^Try Again$/);
  api.get.mockImplementation(() => new Promise(() => {}));
  fireEvent.click(retry);
  await waitFor(() => expect(screen.getByTestId("vet-disclaimer-retry")).toHaveTextContent(/^Trying Again…$/));
  expect(screen.getByTestId("vet-disclaimer-retry")).toBeDisabled();
});
