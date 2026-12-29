import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useInRouterContext, useLocation } from "react-router-dom";
import { AlertTriangle, FileText, RefreshCw, ShieldCheck } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import SentAgreementText from "../components/SentAgreementText";
import AcknowledgementPane from "../components/AcknowledgementPane";
import AmendmentDecision from "../components/AmendmentDecision";
import SignedCopyStatus from "../components/SignedCopyStatus";

const STATUS_TONE = {
  draft: "neutral",
  sent: "warning",
  viewed: "info",
  completed: "success",
  signed: "success",
  expired: "critical",
  declined: "critical",
  voided: "neutral",
  provider_attention: "warning",
};

const KIND_LABEL = {
  document_request: "Document request",
  local_acknowledgement: "Local acknowledgement",
};

// FF-30-R006: a signed change that isn't in effect, or that the barn ended (the list's `signed_change`).
const SIGNED_CHANGE = {
  checking: "This change isn't in effect yet. Its signed copy is still being checked.",
  not_checked: "This change isn't in effect, because its signed copy could not be checked. The earlier signed agreement stands.",
  lapsed: "Lapsed: this change's signed copy could not be checked, so it never took effect. The earlier signed agreement stands.",
};
const statusLabel = (status) => String(status || "pending").replace(/_/g, " ");

// Inside the app's router: each new ?document= link (a notice opened while this page shows, NotificationsBell's
// navigate) is passed on once.
function LinkedDocumentWatcher({ onLink }) {
  // Keyed on the navigation too: the same notice opened again makes a new entry with the same search (CodeRabbit).
  const { search, key } = useLocation();
  useEffect(() => {
    const id = new URLSearchParams(search).get("document");
    if (id) onLink(id);
  }, [search, key, onLink]);
  return null;
}

export default function OwnerDocuments() {
  const [documents, setDocuments] = useState([]);
  const inRouter = useInRouterContext();
  // A notice's link (?document=<id>, core/agreement_amendments.tell_signer) names one document. The list is asked for
  // it by name (it may be beyond the newest hundred), and it stays the target until its card is on screen: then, if
  // focus is still on the page itself, the card comes into view and focus moves to its review, or to the card, once.
  const linked = useRef(new URLSearchParams(window.location.search).get("document"));
  const [linkTick, setLinkTick] = useState(0);
  // The card a link last brought into view: with no change waiting, it says so (the change was withdrawn or decided).
  const [linkedShown, setLinkedShown] = useState(null);
  const [liveSigningEnabled, setLiveSigningEnabled] = useState(false);
  // FF-30-R004 (COMMS_FEATURES=owner_document_contexts): the barns the list was read from, active first.
  const [barns, setBarns] = useState(null);
  // How many of the person's other barns were left out because that barn isn't open to them now (never named).
  const [withheld, setWithheld] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [refreshFailed, setRefreshFailed] = useState(false);

  // A quiet reload (after an acknowledgement was answered, FF-30-R002 PR B) keeps the list on screen, so the card being
  // answered stays where it is. Reads can overlap (two cards answered in turn). A read is shown unless a newer one already
  // has been, or a newer one's failure already said so, so an older read landing late never undoes a newer outcome; only
  // the newest read's failure is said, and only it ends "Loading". A load that was overtaken resolves only once the
  // newest has landed, so a card waiting on its reload sees the page as the newest read leaves it.
  const started = useRef(0);
  const shown = useRef(0);
  // The newest read that landed with a list. A link's target waits for one, so a failed read (which could have been the
  // one bringing a new change) never brings its card into view or says nothing is waiting (CodeRabbit on #2068).
  const succeeded = useRef(0);
  const newest = useRef(null);
  const load = useCallback(async (options) => {
    const quiet = Boolean(options?.quiet);
    const mine = ++started.current;
    if (!quiet) setLoading(true);
    setError(null);
    const read = (async () => {
      try {
        const target = linked.current;
        const response = target
          ? await api.get("/owner-portal/documents", { params: { document: target } })
          : await api.get("/owner-portal/documents");
        if (mine < shown.current) return;
        shown.current = mine;
        succeeded.current = mine;
        setDocuments(response.data.documents || []);
        setLiveSigningEnabled(Boolean(response.data.live_signing_enabled));
        setBarns(response.data.contexts === true ? response.data.barns || [] : null);
        setWithheld(response.data.contexts === true ? Number(response.data.withheld_barns) || 0 : 0);
        setRefreshFailed(false);
      } catch (err) {
        if (mine !== started.current) return;
        // The newest read's failure is what the page now says: an older read landing later changes nothing.
        shown.current = mine;
        // A quiet reload that fails keeps the list as it was (the card just answered stays), and says it may be stale.
        if (quiet) setRefreshFailed(true);
        else setError(err?.response?.data?.detail || "Could not load documents.");
      } finally {
        if (mine === started.current) setLoading(false);
      }
    })();
    newest.current = read;
    let waiting = read;
    await waiting;
    while (newest.current !== waiting) {
      waiting = newest.current;
      await waiting;
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  // The read a link waits for: the list as it stood may not have the change yet (the signed agreement was listed
  // before the change was proposed), so every link reads it again, and its target waits for that read to land
  // (the lead's review of #2002, point 1). The page's own first read counts for a link it was opened with.
  const waitFor = useRef(linked.current ? 1 : 0);
  // A list is on screen (not "Loading", not a failure): only then may a link's read be quiet (point 3), so a failed
  // first load is never cleared into "No documents shared yet".
  const listOnScreen = useRef(false);
  listOnScreen.current = !loading && !error;
  const onLink = useCallback((id) => {
    const pending = linked.current === id && shown.current < waitFor.current;   // a read for it is under way already
    linked.current = id;
    setLinkTick((tick) => tick + 1);
    if (pending) return;
    waitFor.current = started.current + 1;   // the read about to start
    load({ quiet: listOnScreen.current });
  }, [load]);
  // The page's own Refresh is the page: a link's target isn't dropped because Refresh holds focus (point 7).
  const refreshButton = useRef(null);
  const reviewWaits = useRef(0);

  useEffect(() => {
    const id = linked.current;
    if (!id || loading || succeeded.current < waitFor.current) return;
    const card = document.getElementById(`owner-document-${id}`);
    if (!card) return;   // not on screen yet: it stays the target
    const review = card.querySelector("[data-amendment-review]");
    if (!review && documents.some((doc) => doc.id === id && doc.amendment_waiting) && reviewWaits.current < 3) {
      // Its change's review isn't drawn yet (an earlier decision's outcome gives way first): look again then.
      reviewWaits.current += 1;
      setLinkTick((tick) => tick + 1);
      return;
    }
    reviewWaits.current = 0;
    linked.current = null;
    setLinkedShown(id);
    // Only from the page itself: if the person has put focus somewhere meanwhile, nothing comes into view and the
    // target is dropped (the lead's review of #2002).
    const here = document.activeElement;
    if (here && here !== document.body && here !== document.documentElement && here !== refreshButton.current) return;
    card.scrollIntoView?.({ block: "center" });
    if (review) { review.focus(); return; }
    // A card takes focus only here, and only while it holds it: a click in a card never puts focus on the card.
    card.setAttribute("tabindex", "-1");
    card.addEventListener("blur", () => card.removeAttribute("tabindex"), { once: true });
    card.focus();
  }, [documents, loading, linkTick, refreshFailed, error]);

  // Each barn's documents under that barn, in the order the server listed the barns; a barn with none is left out.
  const groups = useMemo(() => {
    if (!barns) return null;
    return barns
      .map((barn) => ({ barn, docs: documents.filter((doc) => doc.barn_id === barn.barn_id) }))
      .filter((group) => group.docs.length > 0);
  }, [barns, documents]);

  const counts = useMemo(() => {
    const next = { pending: 0, completed: 0, expired: 0 };
    documents.forEach((doc) => {
      const status = doc.status || "pending";
      if (["completed", "signed"].includes(status)) next.completed += 1;
      else if (status === "expired") next.expired += 1;
      else next.pending += 1;
    });
    return next;
  }, [documents]);

  return (
    <div data-testid="owner-documents-page">
      {inRouter && <LinkedDocumentWatcher onLink={onLink} />}
      <PageHeader
        eyebrow="Documents"
        title="My Documents"
        subtitle="Review document requests, acknowledgements, and completed status shared with your account."
        action={
          <button type="button" ref={refreshButton} onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="owner-documents-refresh">
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        }
      />

      <Card hover={false} className="mb-6 border-equine-lilac/30 bg-equine-lilac/5">
        <div className="flex items-start gap-3">
          <ShieldCheck className="w-4 h-4 text-equine-lilac mt-0.5 flex-shrink-0" />
          <div className="text-sm text-equine-inkMuted leading-relaxed">
            {barns
              ? "These are the documents your barns have shared with you, grouped by the barn that asked."
              : "These are the documents your barn has shared with you."} Sending a document for signature isn't available here yet.
          </div>
        </div>
      </Card>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-6">
        <Metric label="Pending" value={counts.pending} tone="warning" />
        <Metric label="Completed" value={counts.completed} tone="success" />
        <Metric label="Expired" value={counts.expired} tone="critical" />
      </div>

      {!loading && !error && withheld > 0 && (
        <p className="mb-4 text-sm text-equine-inkMuted" data-testid="owner-documents-withheld">
          {withheld === 1
            ? "One of your barns isn't available to you right now, so its documents aren't shown."
            : `${withheld} of your barns aren't available to you right now, so their documents aren't shown.`}
        </p>
      )}
      {refreshFailed && !loading && !error && (
        <p role="alert" className="mb-4 text-sm text-equine-ink">Your documents couldn't be refreshed, so they may be out of date.</p>
      )}
      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading documents...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Documents unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : documents.length === 0 ? (
        <Empty>
          <FileText strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ink mb-1">No documents shared yet</div>
          <div className="text-sm text-equine-inkMuted">Document requests and local acknowledgements will appear here when the barn shares them.</div>
        </Empty>
      ) : groups ? (
        <div className="space-y-8" data-testid="owner-documents-list">
          {groups.map(({ barn, docs }) => (
            <section key={barn.barn_id} aria-labelledby={`owner-documents-barn-${barn.barn_id}`} data-testid={`owner-documents-barn-${barn.barn_id}`}>
              <div className="mb-3">
                <h2 id={`owner-documents-barn-${barn.barn_id}`} className="font-display text-2xl text-equine-ink">
                  {barn.name || "Your barn"}
                </h2>
                {barn.active && <p className="text-sm text-equine-inkMuted">The barn you're working in</p>}
              </div>
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
                {docs.map((doc) => (
                  <DocumentCard key={`${doc.kind}:${doc.id}`} doc={doc} liveSigningEnabled={liveSigningEnabled} contexts onChanged={() => load({ quiet: true })} linked={linkedShown === doc.id} checked={barn.active !== false} />
                ))}
              </div>
            </section>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5" data-testid="owner-documents-list">
          {documents.map((doc) => (
            <DocumentCard key={`${doc.kind}:${doc.id}`} doc={doc} liveSigningEnabled={liveSigningEnabled} contexts={false} onChanged={() => load({ quiet: true })} linked={linkedShown === doc.id} checked />
          ))}
        </div>
      )}
    </div>
  );
}

// One document's card. With contexts on it also says why the barn asked, who asked, when it's due (not the expiry)
// and when it was requested.
// checked: whether the list read this card's barn for changes waiting (only the active one is): a card from another
// barn isn't said to have none (CodeRabbit on #2068).
function DocumentCard({ doc, liveSigningEnabled, contexts, onChanged, linked, checked }) {
  // An outcome shown on this card (approved, declined or gone) is what the card says; "No change is waiting" never
  // shows beside it, though the list read after it no longer marks the card (the lead on #2068). A decision that
  // wasn't saved shows no outcome, so the line still says why nothing is waiting (CodeRabbit on #2077).
  const [showsOutcome, setShowsOutcome] = useState(false);
  return (
    <Card hover={false} id={`owner-document-${doc.id}`} data-testid={`owner-document-card-${doc.id}`}>
      <div className="flex items-start justify-between gap-3 mb-4">
        <div className="min-w-0">
          <div className="label-eyebrow-muted mb-1">{KIND_LABEL[doc.kind] || "Document"}</div>
          <div className="font-display text-2xl text-equine-ink truncate">{doc.display_name || "Document"}</div>
          <div className="text-sm text-equine-inkMuted capitalize">
            {String(doc.document_type || "document").replace(/_/g, " ")}
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <StatusPill tone={STATUS_TONE[doc.status] || "neutral"}>{statusLabel(doc.status)}</StatusPill>
          {doc.provider_attention && <StatusPill tone="warning">Needs attention</StatusPill>}
        </div>
      </div>

      <div className="space-y-2 text-sm text-equine-inkMuted">
        {contexts && doc.purpose && <Detail label="Purpose" value={doc.purpose} />}
        {contexts && doc.requested_by_name && <Detail label="Asked by" value={doc.requested_by_name} />}
        {contexts && doc.due_at && <Detail label="Due" value={fmtDate(doc.due_at)} />}
        {doc.expires_at && <Detail label="Expires" value={fmtDate(doc.expires_at)} />}
        {contexts && doc.created_at && <Detail label="Requested" value={fmtDate(doc.created_at)} />}
        {doc.signed_at && <Detail label="Acknowledged" value={fmtDate(doc.signed_at)} />}
        {/* No signer count: per-signer state isn't tracked (signed_count stays 0 after creation), so "0 of N
            complete" was false on completed agreements; the status above says where the agreement stands. */}
        <Detail label="Delivery" value={liveSigningEnabled ? "Provider enabled" : "Status only"} />
        {doc.delivery_state === "autoresponded" && (
          <Detail label="Email" value="An automatic reply came back; the email may not have been delivered." />
        )}
      </div>
      {doc.sent_text_available && <SentAgreementText doc={doc} />}
      {/* FF-30-R002 PR B (acknowledgement_receipts): an acknowledgement offered to this person in the app. */}
      {doc.acknowledgement && <AcknowledgementPane doc={doc} onDecided={onChanged} />}
      {/* FF-30-R009 PR B: a change proposed to an agreement this person signed, waiting for their decision. */}
      <AmendmentDecision doc={doc} onDecided={onChanged} onOutcome={setShowsOutcome} />
      {/* Reached by a notice's link (only the amendment notice writes one) with nothing waiting: it says so. */}
      {linked && checked && !showsOutcome && doc.kind === "document_request" && !doc.amendment_waiting && (
        <p className="mt-3 text-[14px] text-equine-ink">
          No change is waiting for your decision on this agreement now. It may have been withdrawn or already decided.
        </p>
      )}
      {SIGNED_CHANGE[doc.signed_change] && (
        <p className="mt-3 text-[14px] text-equine-ink">{SIGNED_CHANGE[doc.signed_change]}</p>
      )}
      <SignedCopyStatus doc={doc} />
    </Card>
  );
}

function Metric({ label, value, tone }) {
  return (
    <Card hover={false} className="p-4">
      <div className="label-eyebrow-muted mb-2">{label}</div>
      <div className="flex items-end justify-between gap-3">
        <div className="font-display text-4xl text-equine-ink leading-none">{value}</div>
        <StatusPill tone={tone}>{label.toLowerCase()}</StatusPill>
      </div>
    </Card>
  );
}

function Detail({ label, value }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span>{label}</span>
      <span className="text-equine-ink text-right">{value}</span>
    </div>
  );
}
