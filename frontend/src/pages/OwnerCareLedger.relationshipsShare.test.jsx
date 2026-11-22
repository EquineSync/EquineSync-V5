// FF-07-R009 on the owner's horse page: Relationships and Ledger access have anchors a link lands on; a refusal there
// says so where a link asked for it, and a failure says so everywhere; "Pending" transfers keep the horse; and Share
// Passport (the lead's L1) is offered only to someone who can share, opening the existing reviewed share.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
// The ledger access panel as a page sees it: what the page asked of it, and whether this person can share.
let mockLedgerProps = [];
let mockCanShare = true;
let mockShareLate = false;   // the share opens only when mockOpenShare() is called (a slow read)
let mockOpenShare = null;
let mockShareFails = false;   // the first read fails; Try again reads it
jest.mock("../components/HorseLedgerAccessPanel", () => function Stub(props) {
  const React = require("react");
  mockLedgerProps.push(props);
  const { onCanShare, onShareTarget, startShare, shareOpened } = props;
  const [ready, setReady] = React.useState(!mockShareLate);
  const [failed, setFailed] = React.useState(mockShareFails);   // a first read that failed, until Try again
  const [opened, setOpened] = React.useState(false);   // as the panel: opened once, not again for a share already opened
  mockOpenShare = () => setReady(true);
  React.useEffect(() => { onCanShare?.(mockCanShare && !failed); }, [onCanShare, failed]);
  React.useEffect(() => { if (startShare && ready && !failed && !shareOpened) setOpened(true); }, [startShare, ready, failed, shareOpened]);
  const open = Boolean(startShare) && opened;
  const kind = !startShare ? false : failed ? "failed" : open ? "share" : false;
  React.useEffect(() => { onShareTarget?.(kind); }, [kind, onShareTarget]);
  if (failed) return <p id={startShare ? "share-passport" : undefined} data-testid="stub-failed">Couldn&apos;t be loaded.
    <button type="button" onClick={() => setFailed(false)}>Try again</button></p>;
  return <>{open ? <form id="share-passport" data-testid="stub-share-form" /> : <div data-testid="stub-ledger" />}
    <button type="button" onClick={() => setOpened((now) => !now)}>Toggle share</button></>;
});
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
// An accepted handover reads Ledger access again, in a new panel.
jest.mock("../components/OwnerHandoverPanel", () => ({ onDecided }) => <button type="button" onClick={onDecided}>Accept handover</button>);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/CuratedTimeline", () => () => <p>Timeline rows</p>);
import OwnerCareLedger from "./OwnerCareLedger";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import { api } from "../lib/api";

const SUMMARY = { horse_id: "Juniper", care_status: "all_clear", summary_cards: [],
  visible_sections: { identity: { name: "Juniper", breed: "Warmblood" } }, recent_owner_requests: [], training_summary: {} };
const refused = () => Promise.reject({ response: { status: 404 } });
let summary;
let relationships;
const serve = () => api.get.mockImplementation((url) => {
  if (url.includes("/owner-summary")) return summary();
  if (url.endsWith("/relationships")) return relationships();
  return refused();
});

function Where() { const { pathname, search, hash } = useLocation(); return <output data-testid="where">{pathname}{search}{hash}</output>; }
// A Share Passport link followed from elsewhere (another tab of the app, a notice), whatever the page shows meanwhile.
function ShareAgain() { return <Link to="/owner/horses/Juniper#share-passport" data-testid="harness-share-again">Share again</Link>; }
const app = (entry) => render(
  <MemoryRouter initialEntries={[entry]}>
    <NavigationOriginTracker identity="alex:horse_owner" />
    <Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes>
    <Where />
    <ShareAgain />
  </MemoryRouter>,
);

let scrolledTo;
beforeEach(() => {
  jest.clearAllMocks();
  resetNavigationOrigins();
  mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
  mockLedgerProps = [];
  mockCanShare = true;
  mockShareLate = false;
  mockShareFails = false;
  summary = () => Promise.resolve({ data: SUMMARY });
  relationships = refused;
  scrolledTo = [];
  Element.prototype.scrollIntoView = function scroll() { scrolledTo.push(this.id); };
  serve();
});

test("a link to the horse's relationships lands on them, and a refusal there says so instead of an empty place", async () => {
  app("/owner/horses/Juniper#relationships");
  expect(await screen.findByTestId("horse-relationships-unavailable")).toHaveTextContent("aren't available to you");
  await waitFor(() => expect(scrolledTo).toContain("relationships"));
});

test("without a link to them, refused relationships show nothing, as before", async () => {
  app("/owner/horses/Juniper");
  await screen.findByTestId("owner-care-ledger");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(expect.stringMatching(/\/relationships$/)));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });   // the refusal is handled
  expect(screen.queryByTestId("horse-relationships-unavailable")).toBeNull();
  expect(screen.getByTestId("owner-relationships-section")).toBeEmptyDOMElement();
});

test("relationships that fail to load say so, with or without a link to them", async () => {
  relationships = () => Promise.reject({ response: { status: 503 } });
  app("/owner/horses/Juniper");
  expect(await screen.findByTestId("horse-relationships-failed")).toHaveTextContent("couldn't be loaded");
});

test("the ledger access section is told of failures always, and of a refusal only where a link asked for it", async () => {
  const { unmount } = app("/owner/horses/Juniper");
  await waitFor(() => expect(mockLedgerProps.length).toBeGreaterThan(0));
  expect(mockLedgerProps.at(-1)).toEqual(expect.objectContaining({ showFailure: true, showUnavailable: false, startShare: null }));
  unmount();
  mockLedgerProps = [];
  app("/owner/horses/Juniper#ledger-access");
  await waitFor(() => expect(mockLedgerProps.at(-1)).toEqual(expect.objectContaining({ showUnavailable: true })));
  await waitFor(() => expect(scrolledTo).toContain("ledger-access"));
});

test("Pending transfers keep the horse, so the Transfers page shows this horse's", async () => {
  app("/owner/horses/Juniper");
  expect(await screen.findByTestId("horse-passport-transfer-pending-link")).toHaveAttribute("href", "/horse-transfers?horse_id=Juniper");
});

test("Share Passport is offered to someone who can share, and opens the reviewed share where it lands", async () => {
  app("/owner/horses/Juniper");
  const link = await screen.findByTestId("owner-share-passport-link");
  expect(link).toHaveTextContent("Share Passport");
  expect(link).toHaveAttribute("href", "/owner/horses/Juniper#share-passport");
  fireEvent.click(link);
  await waitFor(() => expect(mockLedgerProps.at(-1)).toEqual(expect.objectContaining({ startShare: expect.any(String), showUnavailable: true })));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  // Followed again (after the form was closed, say), it is a new request to open the share, not the same one.
  const first = mockLedgerProps.at(-1).startShare;
  fireEvent.click(screen.getByTestId("owner-share-passport-link"));
  await waitFor(() => expect(mockLedgerProps.at(-1).startShare).not.toBe(first));
  expect(mockLedgerProps.at(-1).startShare).toEqual(expect.any(String));
});

test("someone who can't share is offered no Share Passport link", async () => {
  mockCanShare = false;
  app("/owner/horses/Juniper");
  await waitFor(() => expect(mockLedgerProps.length).toBeGreaterThan(0));
  await screen.findByTestId("owner-care-ledger");
  expect(screen.queryByTestId("owner-share-passport-link")).toBeNull();
});

test("Pat follows the Share Passport link with no access: no horse, no share, and a way back", async () => {
  mockActor = { id: "pat", role: "horse_owner", barn_id: "barn-z", workspace: "barn" };
  summary = refused;
  app("/owner/horses/Juniper#share-passport");
  expect(await screen.findByRole("alert")).toHaveTextContent("Care is unavailable in this account or facility.");
  expect(screen.queryByText("Juniper")).toBeNull();
  expect(screen.queryByTestId("stub-share-form")).toBeNull();
  expect(mockLedgerProps).toEqual([]);
  // A deep link has no page it came from, so the way back is the owner's own home.
  expect(screen.getByText("Back to My Horses")).toHaveAttribute("href", "/my-horses");
});

test("a share whose read takes longer than the landing's hold is still landed on once it opens", async () => {
  mockShareLate = true;
  app("/owner/horses/Juniper#share-passport");
  await screen.findByTestId("owner-care-ledger");
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 3300)); });   // past the 3 s hold
  expect(scrolledTo).not.toContain("share-passport");
  act(() => mockOpenShare());
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
}, 10000);

test("once a Share Passport link has landed, a new ledger access panel (after a handover) neither reopens the share nor moves the page", async () => {
  app("/owner/horses/Juniper#share-passport");
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 3300)); });   // the first landing's hold is over
  const landings = scrolledTo.length;
  const panels = mockLedgerProps.length;
  fireEvent.click(screen.getByText("Accept handover"));
  await waitFor(() => expect(mockLedgerProps.length).toBeGreaterThan(panels));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 400)); });
  expect(screen.queryByTestId("stub-share-form")).toBeNull();
  expect(scrolledTo.length).toBe(landings);
  // Following the link again is a new request: the share opens and the page lands on it.
  fireEvent.click(screen.getByTestId("owner-share-passport-link"));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo.length).toBeGreaterThan(landings));
}, 10000);

test("once the link has landed, closing the share and opening it with the panel's own button doesn't move the page", async () => {
  app("/owner/horses/Juniper#share-passport");
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 3300)); });   // the landing's hold is over
  const landings = scrolledTo.length;
  fireEvent.click(screen.getByText("Toggle share"));   // Close
  fireEvent.click(screen.getByText("Toggle share"));   // and the panel's own Share Passport
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 400)); });
  expect(scrolledTo.length).toBe(landings);
}, 10000);

test("a share link that lands on a failed read lands again on the share that Try again opens", async () => {
  mockShareFails = true;
  app("/owner/horses/Juniper#share-passport");
  expect(await screen.findByTestId("stub-failed")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo).toContain("share-passport"));
  const landings = scrolledTo.length;
  fireEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  await waitFor(() => expect(scrolledTo.length).toBeGreaterThan(landings));
});

test("a summary read that fails clears the share's target, so a Share Passport link followed meanwhile opens once the page is back", async () => {
  app("/owner/horses/Juniper#share-passport");
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
  summary = () => Promise.reject({ response: { status: 503 } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByRole("alert");
  fireEvent.click(screen.getByTestId("harness-share-again"));   // a new request to open the share, while the page can't show it
  summary = () => Promise.resolve({ data: SUMMARY });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("stub-share-form")).toBeInTheDocument();
});
