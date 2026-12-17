// FF-30-R009 PR B: My Documents offers a waiting change for the person's decision on its card, and reads the list
// again once they've decided.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`,
  document_type: "boarding_facility_services_agreement", status: "completed", required_signer_count: 1, ...extra });
const PROPOSAL = { number: 2, signing_live: false, effective_from: "2026-12-24", effects: "Board moves.",
  terms_hash: "h".repeat(64), before: { version: 1, text: "old" }, after: { version: 2, text: "new" },
  changed_lines: [{ removed: "old", added: "new" }] };
const card = id => screen.getByTestId(`owner-document-card-${id}`);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      return { data: { documents: [doc("waiting", { amendment_waiting: { number: 2 } }), doc("plain")], live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/waiting/amendment") return { data: PROPOSAL };
    throw new Error(`unexpected ${url}`);
  });
});

test("only the card with a change waiting offers it, and deciding reads the list again", async () => {
  api.post.mockResolvedValue({ data: { accepted: true } });
  await act(async () => { render(<OwnerDocuments />); });
  expect(within(card("plain")).queryByRole("button", { name: /Review the proposed change/ })).not.toBeInTheDocument();
  await act(async () => {
    fireEvent.click(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" }));
  });
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/owner-portal/documents").length;
  const before = reads();
  await act(async () => { fireEvent.click(within(card("waiting")).getByRole("button", { name: "Approve the change" })); });
  expect(api.post).toHaveBeenCalledWith("/owner-portal/documents/waiting/amendment/2/decision", { accept: true, terms_hash: "h".repeat(64) });
  expect(reads()).toBe(before + 1);
});

test.each([
  ["waiting", () => within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" })],
  ["plain", () => card("plain")],
])("a notice's link to %s brings its card into view and moves focus there", async (id, target) => {
  window.history.pushState({}, "", `/owner-documents?document=${id}`);
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(target()).toHaveFocus();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a notice opened while My Documents is showing brings its card into view", async () => {
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  await act(async () => { go("/owner-documents?document=waiting"); });
  expect(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" })).toHaveFocus();
});

test("a notice opened while My Documents is showing asks for a document beyond the list by name", async () => {
  api.get.mockImplementation(async (url, options) => {
    if (url === "/owner-portal/documents") {
      const extra = options?.params?.document === "far" ? [doc("far")] : [];
      return { data: { documents: [doc("plain"), ...extra], live_signing_enabled: false } };
    }
    throw new Error(`unexpected ${url}`);
  });
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  expect(screen.queryByTestId("owner-document-card-far")).not.toBeInTheDocument();
  await act(async () => { go("/owner-documents?document=far"); });
  expect(api.get).toHaveBeenLastCalledWith("/owner-portal/documents", { params: { document: "far" } });
  expect(card("far")).toHaveFocus();
});

test("a linked document beyond the list is asked for by name, and its card takes focus", async () => {
  api.get.mockImplementation(async (url, options) => {
    if (url === "/owner-portal/documents") {
      const extra = options?.params?.document === "far" ? [doc("far")] : [];
      return { data: { documents: [doc("plain"), ...extra], live_signing_enabled: false } };
    }
    throw new Error(`unexpected ${url}`);
  });
  window.history.pushState({}, "", "/owner-documents?document=far");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(api.get).toHaveBeenCalledWith("/owner-portal/documents", { params: { document: "far" } });
    expect(card("far")).toHaveFocus();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a link's target waits for its card while the page still says it's loading", async () => {
  const answers = [];
  api.get.mockImplementation(url => (url === "/owner-portal/documents"
    ? new Promise(resolve => answers.push(resolve)) : Promise.reject(new Error(`unexpected ${url}`))));
  const list = { data: { documents: [doc("plain")], live_signing_enabled: false } };
  window.history.pushState({}, "", "/owner-documents?document=plain");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: /Refresh/ })); });
    await act(async () => { answers[0](list); });   // the older read lands first, while the newer one still loads
    await act(async () => { answers[1](list); });
    expect(card("plain")).toHaveFocus();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

// #2002, the lead's review (7725388228): only the linked card takes focus, and only from the page itself.
test("no card can take focus of its own", async () => {
  await act(async () => { render(<OwnerDocuments />); });
  expect(card("plain")).not.toHaveAttribute("tabindex");
  expect(card("waiting")).not.toHaveAttribute("tabindex");
});

test("a linked card with no review takes focus only while it holds it", async () => {
  const scrolled = jest.fn();
  Element.prototype.scrollIntoView = scrolled;
  window.history.pushState({}, "", "/owner-documents?document=plain");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(card("plain")).toHaveFocus();
    expect(card("plain")).toHaveAttribute("tabindex", "-1");
    expect(scrolled).toHaveBeenCalledWith({ block: "center" });
    expect(card("waiting")).not.toHaveAttribute("tabindex");
    act(() => { card("plain").blur(); });
    expect(card("plain")).not.toHaveAttribute("tabindex");
  } finally {
    delete Element.prototype.scrollIntoView;
    window.history.pushState({}, "", "/");
  }
});

test("a linked card with a review moves focus to the review, and the card stays unfocusable", async () => {
  window.history.pushState({}, "", "/owner-documents?document=waiting");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" })).toHaveFocus();
    expect(card("waiting")).not.toHaveAttribute("tabindex");
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a link's target never takes focus from where the person moved it, and is dropped", async () => {
  const answers = [];
  api.get.mockImplementation(url => (url === "/owner-portal/documents"
    ? new Promise(resolve => answers.push(resolve)) : Promise.reject(new Error(`unexpected ${url}`))));
  const list = { data: { documents: [doc("plain")], live_signing_enabled: false } };
  const scrolled = jest.fn();
  Element.prototype.scrollIntoView = scrolled;
  window.history.pushState({}, "", "/owner-documents?document=plain");
  try {
    await act(async () => { render(<><button type="button">Elsewhere</button><OwnerDocuments /></>); });
    const elsewhere = screen.getByRole("button", { name: "Elsewhere" });
    act(() => { elsewhere.focus(); });   // the person moved on while the list loaded
    await act(async () => { answers[0](list); });
    expect(elsewhere).toHaveFocus();
    expect(scrolled).not.toHaveBeenCalled();
    expect(card("plain")).not.toHaveAttribute("tabindex");
    // Dropped: back on the page, a later read neither asks for it by name nor takes focus.
    act(() => { elsewhere.blur(); });
    const refresh = screen.getByRole("button", { name: /Refresh/ });
    await act(async () => { fireEvent.click(refresh); });
    await act(async () => { answers[1](list); });
    expect(api.get).toHaveBeenLastCalledWith("/owner-portal/documents");
    expect(card("plain")).not.toHaveFocus();
    expect(scrolled).not.toHaveBeenCalled();
  } finally {
    delete Element.prototype.scrollIntoView;
    window.history.pushState({}, "", "/");
  }
});

// #2002's carried items: a link to a card with nothing waiting says so; the same link opened twice works twice.
test("a linked card whose change is no longer waiting says so in one line", async () => {
  window.history.pushState({}, "", "/owner-documents?document=plain");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(within(card("plain")).getByText(
      "No change is waiting for your decision on this agreement now. It may have been withdrawn or already decided.",
    )).toBeInTheDocument();
    expect(within(card("waiting")).queryByText(/No change is waiting/)).not.toBeInTheDocument();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a linked card with a change waiting offers it, and says nothing more", async () => {
  window.history.pushState({}, "", "/owner-documents?document=waiting");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    expect(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" })).toHaveFocus();
    expect(screen.queryByText(/No change is waiting/)).not.toBeInTheDocument();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("an ordinary visit says nothing about changes on cards", async () => {
  await act(async () => { render(<OwnerDocuments />); });
  expect(screen.queryByText(/No change is waiting/)).not.toBeInTheDocument();
});

test("the same notice opened twice while My Documents shows brings its card back into view", async () => {
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  const reviewButton = () => within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" });
  await act(async () => { go("/owner-documents?document=waiting"); });
  expect(reviewButton()).toHaveFocus();
  act(() => { reviewButton().blur(); });
  await act(async () => { go("/owner-documents?document=waiting"); });
  expect(reviewButton()).toHaveFocus();
});

// #2002's points 1, 2, 3 and 7 (7728030090).
test("a notice opened while My Documents shows reads the list again and waits for that read", async () => {
  // Point 1: the signed agreement was listed before the change was proposed, so its card has nothing to review yet.
  const reads = [];
  api.get.mockImplementation(url => (url === "/owner-portal/documents"
    ? new Promise(resolve => reads.push(resolve)) : Promise.reject(new Error(`unexpected ${url}`))));
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  await act(async () => { reads.forEach(resolve => resolve({ data: { documents: [doc("plain")], live_signing_enabled: false } })); });
  const before = reads.length;
  await act(async () => { go("/owner-documents?document=plain"); });
  expect(reads.length).toBe(before + 1);   // read again, though the card is already listed
  expect(card("plain")).not.toHaveFocus();   // the target waits for that read
  await act(async () => {
    reads[reads.length - 1]({ data: { documents: [doc("plain", { amendment_waiting: { number: 2 } })], live_signing_enabled: false } });
  });
  expect(within(card("plain")).getByRole("button", { name: "Review the proposed change: Agreement plain" })).toHaveFocus();
});

test("a second change's notice for the same agreement brings its review into view", async () => {
  // Point 2: decline, a new proposal, then its notice: the same link, a new navigation.
  let waiting = { number: 2 };
  api.get.mockImplementation(async (url) => {
    if (url === "/owner-portal/documents") {
      return { data: { documents: [doc("plain", waiting ? { amendment_waiting: waiting } : {})], live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/plain/amendment") return { data: { ...PROPOSAL, number: waiting?.number || 2 } };
    throw new Error(`unexpected ${url}`);
  });
  api.post.mockImplementation(async () => { waiting = null; return { data: { accepted: false } }; });
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  const review = () => within(card("plain")).getByRole("button", { name: "Review the proposed change: Agreement plain" });
  await act(async () => { go("/owner-documents?document=plain"); });
  expect(review()).toHaveFocus();
  await act(async () => { fireEvent.click(review()); });
  await act(async () => { fireEvent.click(within(card("plain")).getByRole("button", { name: "Decline the change" })); });
  act(() => { document.activeElement?.blur(); });
  waiting = { number: 3 };   // a new proposal, and its notice
  await act(async () => { go("/owner-documents?document=plain"); });
  expect(review()).toHaveFocus();
});

test("a notice opened after the list failed to load never says no documents were shared", async () => {
  // Point 3: both reads fail; the page keeps saying it couldn't load them.
  api.get.mockRejectedValue({ response: { status: 503, data: { detail: "Documents are unavailable just now." } } });
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  expect(screen.getByText("Documents unavailable")).toBeInTheDocument();
  await act(async () => { go("/owner-documents?document=plain"); });
  expect(screen.getByText("Documents unavailable")).toBeInTheDocument();
  expect(screen.queryByText("No documents shared yet")).not.toBeInTheDocument();
});

test("Refresh after a failed first load still brings the linked card into view", async () => {
  // Point 7: a real click puts focus on Refresh; Refresh is the page's own, so the target isn't dropped.
  api.get.mockRejectedValueOnce({ response: { status: 503, data: { detail: "Try again." } } })
    .mockResolvedValue({ data: { documents: [doc("plain")], live_signing_enabled: false } });
  window.history.pushState({}, "", "/owner-documents?document=plain");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    const refresh = screen.getByRole("button", { name: /Refresh/ });
    act(() => { refresh.focus(); });
    await act(async () => { fireEvent.click(refresh); });
    expect(card("plain")).toHaveFocus();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

// --- The C3 follow-up: the lead's note on #2068 (7787249496) and CodeRabbit's findings there ---------------------------

test("after a decision on a linked card, it never says no change is waiting beside the outcome", async () => {
  // The lead's note: the list read after deciding no longer marks the card, but the decision made there is what it says.
  let decided = false;
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      return { data: { documents: [doc("waiting", decided ? {} : { amendment_waiting: { number: 2 } }), doc("plain")],
        live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/waiting/amendment") return { data: PROPOSAL };
    throw new Error(`unexpected ${url}`);
  });
  api.post.mockImplementation(async () => { decided = true; return { data: { accepted: true } }; });
  window.history.pushState({}, "", "/owner-documents?document=waiting");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    await act(async () => {
      fireEvent.click(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" }));
    });
    await act(async () => { fireEvent.click(within(card("waiting")).getByRole("button", { name: "Approve the change" })); });
    expect(within(card("waiting")).getByText(/You approved this change/)).toBeInTheDocument();
    expect(within(card("waiting")).queryByText(/No change is waiting/)).not.toBeInTheDocument();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a decision on a linked card that wasn't saved, and shows no outcome, still says why nothing is waiting", async () => {
  // CodeRabbit on #2077: only an outcome shown on the card keeps the line away, not a decision that failed.
  let withdrawn = false;
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      return { data: { documents: [doc("waiting", withdrawn ? {} : { amendment_waiting: { number: 2 } }), doc("plain")],
        live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/waiting/amendment") {
      if (withdrawn) throw Object.assign(new Error("unavailable"), { response: { status: 503 } });
      return { data: PROPOSAL };
    }
    throw new Error(`unexpected ${url}`);
  });
  api.post.mockImplementation(async () => {
    withdrawn = true;
    throw Object.assign(new Error("withdrawn"), { response: { status: 409, data: { detail: "This change was withdrawn." } } });
  });
  window.history.pushState({}, "", "/owner-documents?document=waiting");
  try {
    await act(async () => { render(<OwnerDocuments />); });
    await act(async () => {
      fireEvent.click(within(card("waiting")).getByRole("button", { name: "Review the proposed change: Agreement waiting" }));
    });
    await act(async () => { fireEvent.click(within(card("waiting")).getByRole("button", { name: "Decline the change" })); });
    expect(within(card("waiting")).queryByText(/You declined this change/)).not.toBeInTheDocument();
    expect(within(card("waiting")).getByText(
      "No change is waiting for your decision on this agreement now. It may have been withdrawn or already decided.",
    )).toBeInTheDocument();
  } finally {
    window.history.pushState({}, "", "/");
  }
});

test("a notice's link whose read fails keeps its target, and says nothing until a read lands", async () => {
  // CodeRabbit (4942951964): the failed read could have been the one that brought a new change.
  let fail = false;
  let waiting = false;
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      if (fail) throw { response: { status: 503, data: { detail: "Try again." } } };
      return { data: { documents: [doc("plain", waiting ? { amendment_waiting: { number: 2 } } : {})], live_signing_enabled: false } };
    }
    if (url === "/owner-portal/documents/plain/amendment") return { data: PROPOSAL };
    throw new Error(`unexpected ${url}`);
  });
  let go;
  function Grab() { go = useNavigate(); return null; }
  await act(async () => {
    render(<MemoryRouter initialEntries={["/owner-documents"]}><Grab /><OwnerDocuments /></MemoryRouter>);
  });
  fail = true;
  await act(async () => { go("/owner-documents?document=plain"); });
  expect(within(card("plain")).queryByText(/No change is waiting/)).not.toBeInTheDocument();
  fail = false;
  waiting = true;
  const refresh = screen.getByRole("button", { name: /Refresh/ });
  act(() => { refresh.focus(); });
  await act(async () => { fireEvent.click(refresh); });
  expect(within(card("plain")).getByRole("button", { name: "Review the proposed change: Agreement plain" })).toHaveFocus();
});

test.each([
  ["home", true],
  ["away", false],
])("a linked card in the %s barn says no change is waiting only where the list checked (%s)", async (id, says) => {
  // CodeRabbit (review 6367495178): only the active barn's changes are marked, so a card from another barn isn't
  // said to have none.
  api.get.mockImplementation(async url => {
    if (url === "/owner-portal/documents") {
      return { data: { contexts: true, withheld_barns: 0, live_signing_enabled: false,
        barns: [{ barn_id: "b-home", name: "Home barn", active: true }, { barn_id: "b-other", name: "Other barn", active: false }],
        documents: [doc("home", { barn_id: "b-home" }), doc("away", { barn_id: "b-other" })] } };
    }
    throw new Error(`unexpected ${url}`);
  });
  window.history.pushState({}, "", `/owner-documents?document=${id}`);
  try {
    await act(async () => { render(<OwnerDocuments />); });
    const line = within(card(id)).queryByText(/No change is waiting/);
    if (says) expect(line).toBeInTheDocument();
    else expect(line).not.toBeInTheDocument();
  } finally {
    window.history.pushState({}, "", "/");
  }
});
