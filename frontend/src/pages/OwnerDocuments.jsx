import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, FileText, RefreshCw, ShieldCheck } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import SentAgreementText from "../components/SentAgreementText";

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

const statusLabel = (status) => String(status || "pending").replace(/_/g, " ");

export default function OwnerDocuments() {
  const [documents, setDocuments] = useState([]);
  const [liveSigningEnabled, setLiveSigningEnabled] = useState(false);
  // FF-30-R004 (COMMS_FEATURES=owner_document_contexts): the barns the list was read from, active first.
  const [barns, setBarns] = useState(null);
  // How many of the person's other barns were left out because that barn isn't open to them now (never named).
  const [withheld, setWithheld] = useState(0);
  // FF-30-R002 (COMMS_FEATURES=optional_consents): Required and Optional are shown apart.
  const [optionalConsents, setOptionalConsents] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await api.get("/owner-portal/documents");
      setDocuments(response.data.documents || []);
      setLiveSigningEnabled(Boolean(response.data.live_signing_enabled));
      setBarns(response.data.contexts === true ? response.data.barns || [] : null);
      setWithheld(response.data.contexts === true ? Number(response.data.withheld_barns) || 0 : 0);
      setOptionalConsents(response.data.optional_consents === true);
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load documents.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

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
      // Saying no to an optional consent is an answer, not something still waiting (FF-30-R002).
      if (doc.consent === "optional" && status === "declined") return;
      if (["completed", "signed"].includes(status)) next.completed += 1;
      else if (status === "expired") next.expired += 1;
      else next.pending += 1;
    });
    return next;
  }, [documents]);

  return (
    <div data-testid="owner-documents-page">
      <PageHeader
        eyebrow="Documents"
        title="My Documents"
        subtitle="Review document requests, acknowledgements, and completed status shared with your account."
        action={
          <button type="button" onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="owner-documents-refresh">
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        }
      />

      <Card hover={false} className="mb-6 border-equine-lilac/30 bg-equine-lilac/5">
        <div className="flex items-start gap-3">
          <ShieldCheck className="w-4 h-4 text-equine-lilac mt-0.5 flex-shrink-0" />
          <div className="text-[13px] text-equine-inkMuted leading-relaxed">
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
        <p className="mb-4 text-[13px] text-equine-inkMuted" data-testid="owner-documents-withheld">
          {withheld === 1
            ? "One of your barns isn't available to you right now, so its documents aren't shown."
            : `${withheld} of your barns aren't available to you right now, so their documents aren't shown.`}
        </p>
      )}
      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading documents...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Documents unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : documents.length === 0 ? (
        <Empty>
          <FileText strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No documents shared yet</div>
          <div className="text-[13px] text-equine-inkMuted">Document requests and local acknowledgements will appear here when the barn shares them.</div>
        </Empty>
      ) : groups ? (
        <div className="space-y-8" data-testid="owner-documents-list">
          {groups.map(({ barn, docs }) => (
            <section key={barn.barn_id} aria-labelledby={`owner-documents-barn-${barn.barn_id}`} data-testid={`owner-documents-barn-${barn.barn_id}`}>
              <div className="mb-3">
                <h2 id={`owner-documents-barn-${barn.barn_id}`} className="font-display text-2xl text-equine-ink">
                  {barn.name || "Your barn"}
                </h2>
                {barn.active && <p className="text-[12.5px] text-equine-inkMuted">The barn you're working in</p>}
              </div>
              <DocumentGrid docs={docs} liveSigningEnabled={liveSigningEnabled} contexts optionalConsents={optionalConsents}
                testid={`owner-documents-barn-${barn.barn_id}`} Heading="h3" />
            </section>
          ))}
        </div>
      ) : (
        <div data-testid="owner-documents-list">
          <DocumentGrid docs={documents} liveSigningEnabled={liveSigningEnabled} contexts={false}
            optionalConsents={optionalConsents} testid="owner-documents" Heading="h2" />
        </div>
      )}
    </div>
  );
}

// The cards for one list. With optional consents on: Required (the server says a role, workflow or customer type
// requires it), Optional (saying no holds up nothing else), then everything else, such as a lease agreement or a
// local acknowledgement, under Other documents. A group with nothing in it is left out.
const GROUPS = [
  { key: "required", title: "Required", match: (doc) => doc.consent === "required" },
  { key: "optional", title: "Optional", match: (doc) => doc.consent === "optional",
    note: "You don't have to sign these. Not signing them never holds up anything else." },
  { key: "other", title: "Other documents", match: (doc) => doc.consent !== "required" && doc.consent !== "optional" },
];

function DocumentGrid({ docs, liveSigningEnabled, contexts, optionalConsents, testid, Heading }) {
  const cards = (list) => (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
      {list.map((doc) => (
        <DocumentCard key={`${doc.kind}:${doc.id}`} doc={doc} liveSigningEnabled={liveSigningEnabled} contexts={contexts} />
      ))}
    </div>
  );
  if (!optionalConsents) return cards(docs);
  return (
    <div className="space-y-5">
      {GROUPS.map((group) => {
        const list = docs.filter(group.match);
        if (list.length === 0) return null;
        return (
          <div key={group.key} data-testid={`${testid}-${group.key}`}>
            <Heading className={`label-eyebrow-muted ${group.note ? "mb-1" : "mb-2"}`}>{group.title}</Heading>
            {group.note && <p className="mb-2 text-[13px] text-equine-inkMuted">{group.note}</p>}
            {cards(list)}
          </div>
        );
      })}
    </div>
  );
}

// One document's card. With contexts on it also says why the barn asked, who asked, when it's due (not the expiry)
// and when it was requested.
function DocumentCard({ doc, liveSigningEnabled, contexts }) {
  return (
    <Card hover={false} data-testid={`owner-document-card-${doc.id}`}>
      <div className="flex items-start justify-between gap-3 mb-4">
        <div className="min-w-0">
          <div className="label-eyebrow-muted mb-1">{KIND_LABEL[doc.kind] || "Document"}</div>
          <div className="font-display text-2xl text-equine-ink truncate">{doc.display_name || "Document"}</div>
          <div className="text-[12.5px] text-equine-inkMuted capitalize">
            {String(doc.document_type || "document").replace(/_/g, " ")}
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          {/* Saying no to an optional consent is a choice, not a problem, so it isn't shown in the warning colour. */}
          <StatusPill tone={doc.consent === "optional" && doc.status === "declined" ? "neutral" : STATUS_TONE[doc.status] || "neutral"}>
            {statusLabel(doc.status)}
          </StatusPill>
          {doc.provider_attention && <StatusPill tone="warning">Needs attention</StatusPill>}
        </div>
      </div>

      <div className="space-y-2 text-[13px] text-equine-inkMuted">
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
