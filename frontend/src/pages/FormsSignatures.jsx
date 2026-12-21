import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { AlertTriangle, FileSignature, PenLine, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import AgreementTextCard from "../components/AgreementTextCard";
import DocuSignSendAction, { SENDABLE_MODES, sendActions, copiesNotSent } from "../components/DocuSignSendAction";
import AcknowledgementOffer from "../components/AcknowledgementOffer";
import AgreementAmendments from "../components/AgreementAmendments";
import SignedCopyStatus from "../components/SignedCopyStatus";
import SignedCopyFooting from "../components/SignedCopyFooting";
import PaperworkReviewCard from "../components/PaperworkReviewCard";

const STATUSES = ["draft", "sent", "signed", "expired"];
const STATUS_TONE = { draft: "neutral", sent: "warning", signed: "success", expired: "critical" };
const DISPLAY_LABELS = { draft: "draft", sent: "ready locally", signed: "acknowledged locally", expired: "expired" };
const ADD_FIELDS = [
  { key: "form_name", label: "Form", required: true, placeholder: "Form name", full: true },
  { key: "recipient_name", label: "Recipient", placeholder: "Recipient name" },
  { key: "status", label: "Status", kind: "select", opts: STATUSES },
  { key: "signature_provider", label: "Provider", kind: "select", opts: ["internal", "docusign_ready"] },
  { key: "signed_at", label: "Signed at", type: "date" },
];
const TEMPLATE_STATUS = ["draft", "active", "archived"];
const MINOR_STATUSES = ["adult", "minor_13_to_17", "under_13", "unknown"];

function isDocumentSetupRefused(error) {
  // Only the document management gate can establish this reason.
  const path = error?.config?.url;
  const managedRead = path === "/document-signatures/templates" || path === "/document-signatures/requests";
  return managedRead && error.response?.status === 403 && error.response?.data?.detail === "Admin/Manager only";
}

const EMERGENCY_VET_FORM = "emergency_vet_authorization";

export default function FormsSignatures() {
  const [records, setRecords] = useState([]);
  const [documentTypes, setDocumentTypes] = useState({});
  const [templates, setTemplates] = useState([]);
  // A card holds unsaved agreement text, so one that has opened stays: the list only grows, whatever a newer template
  // or a reload does to the order. It keeps its place in `templates`, so a failed reload must not empty that either.
  const [allTemplates, setAllTemplates] = useState(false);
  const shownTemplates = useRef(new Set());
  const [allRequests, setAllRequests] = useState(false);
  const [requests, setRequests] = useState([]);
  // FF-30-R004 (COMMS_FEATURES=owner_document_contexts): a request can say why it's asked for and when it's due.
  const [contextsOn, setContextsOn] = useState(false);
  const [boardingTermsOn, setBoardingTermsOn] = useState(false);
  const [acknowledgementsOn, setAcknowledgementsOn] = useState(false);
  // FF-30-R009 PR B (COMMS_FEATURES=agreement_amendments, with signature sending): a signed request can be amended.
  const [amendmentsOn, setAmendmentsOn] = useState(false);
  const [documentSetup, setDocumentSetup] = useState({ pending: true, failure: null });
  const requestExplanationId = useId();
  const listsFailed = Boolean(documentSetup.failure);
  const listsCurrent = !documentSetup.pending && !listsFailed;
  const requestDisabled = templates.length === 0;
  let requestExplanation;
  if (requestDisabled) {
    if (documentSetup.pending) requestExplanation = "Checking for document templates…";
    else if (documentSetup.failure === "refused") {
      requestExplanation = "This account can’t access document setup. Contact your barn’s management if you need a request.";
    } else if (listsFailed) {
      requestExplanation = "Document setup couldn’t be loaded. Use Refresh to try again.";
    } else {
      requestExplanation = "Register a document template before creating a request.";
    }
  }
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [templateOpen, setTemplateOpen] = useState(false);
  const [requestOpen, setRequestOpen] = useState(false);
  const [savingId, setSavingId] = useState(null);
  const [providerReadiness, setProviderReadiness] = useState(null);
  // FF-30-R006: null while sending for signature is switched off here (the route answers 404).
  const [modeRead, setModeRead] = useState(null);
  const [listVersion, setListVersion] = useState(0);
  const sendMode = modeRead?.version === listVersion ? modeRead.data : null;
  const sendingOn = SENDABLE_MODES.includes(sendMode?.mode);
  // FF-30-R005 PR A: the last load whose mode read found sending on (0 until one does, so always while it is off).
  // Each new one reads the stored text versions again, so the version a send names is the one shown to review. It
  // never drops back: a reload, or a mode read that fails, leaves the card and any draft in it as they were.
  const [textsKey, setTextsKey] = useState(0);
  // A pending command belongs to its request even if a refresh temporarily removes the row.
  const [sendingRequests, setSendingRequests] = useState(() => new Set());
  const setRequestSending = (id, pending) => setSendingRequests(previous => {
    const next = new Set(previous);
    if (pending) next.add(id);
    else next.delete(id);
    return next;
  });

  // Only the latest load can publish either the request list or its delivery mode.
  const latestLoad = useRef(0);
  const loadDocumentWorkflow = useCallback(async () => {
    const mine = ++latestLoad.current;
    setDocumentSetup(previous => ({ ...previous, pending: true }));
    let knownRefusal = false;
    const observeManagedRefusal = read => read.catch(error => {
      // Another read may have already shown the generic failure for this load.
      if (mine === latestLoad.current && isDocumentSetupRefused(error)) {
        knownRefusal = true;
        setDocumentSetup({ pending: false, failure: "refused" });
      }
      throw error;
    });
    try {
      const modeRequest = api.get("/document-signatures/docusign-send/mode").catch(() => null);
      const [typesRes, templatesRes, requestsRes] = await Promise.all([
        api.get("/document-signatures/document-types"),
        observeManagedRefusal(api.get("/document-signatures/templates")),
        observeManagedRefusal(api.get("/document-signatures/requests")),
      ]);
      if (mine !== latestLoad.current) return;
      setDocumentTypes(typesRes.data.document_types || {});
      setTemplates(templatesRes.data.templates || []);
      setRequests(requestsRes.data.requests || []);
      setContextsOn(requestsRes.data.owner_contexts_enabled === true);
      setBoardingTermsOn(requestsRes.data.boarding_agreement_terms_enabled === true);
      setAcknowledgementsOn(requestsRes.data.acknowledgement_receipts_enabled === true);
      setAmendmentsOn(requestsRes.data.agreement_amendments_enabled === true);
      setListVersion(mine);
      setDocumentSetup({ pending: false, failure: null });
      // Forms and document setup can finish while the optional mode read is pending.
      modeRequest.then(reply => {
        if (mine !== latestLoad.current) return;
        setModeRead({ version: mine, data: reply?.data || null });
        if (SENDABLE_MODES.includes(reply?.data?.mode)) setTextsKey(mine);
      });
    } catch {
      if (mine === latestLoad.current) {
        setDocumentSetup({ pending: false, failure: knownRefusal ? "refused" : "unavailable" });
      }
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [r] = await Promise.all([
        api.get("/feature-modules/forms-signatures"),
        loadDocumentWorkflow(),
      ]);
      setRecords(r.data.records || []);
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load forms.");
    } finally {
      setLoading(false);
    }
  }, [loadDocumentWorkflow]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    api.get("/document-signatures/providers")
      .then((r) => setProviderReadiness(r.data))
      .catch(() => setProviderReadiness(null));
  }, []);

  const stats = useMemo(() => Object.fromEntries(STATUSES.map((status) => [
    status,
    records.filter((record) => ((record.data || {}).status || "draft") === status).length,
  ])), [records]);
  const documentTypeOptions = useMemo(() => Object.keys(documentTypes).sort(), [documentTypes]);
  const templateOptions = useMemo(() => templates.map((template) => template.id), [templates]);
  // #1588: the emergency veterinary care authorization names the horse it is for (and no other form does). The
  // barn's current horses are read when the request sheet opens; the server checks that the subject owns the one chosen.
  const emergencyTemplateIds = useMemo(() => new Set(templates
    .filter(template => template.document_type === EMERGENCY_VET_FORM).map(template => template.id)), [templates]);
  const namesHorse = form => emergencyTemplateIds.has(form.template_id);
  const [horses, setHorses] = useState([]);
  const offersHorses = requestOpen && emergencyTemplateIds.size > 0;
  useEffect(() => {
    setHorses([]);
    if (!offersHorses) return undefined;
    let live = true;
    api.get("/horses")
      .then(response => {
        if (live) setHorses((Array.isArray(response?.data) ? response.data : []).filter(h => h?.id && !h.archived_at));
      })
      .catch(() => { if (live) setHorses([]); });
    return () => { live = false; };
  }, [offersHorses]);
  const horseOptions = useMemo(() => horses.map(horse => ({ v: horse.id, l: horse.name || horse.id })), [horses]);
  const showsBoardingTerm = form => boardingTermsOn && Boolean(form.subject_user_id) && templates.some(template =>
    template.id === form.template_id && template.document_type === "boarding_facility_services_agreement");
  const hasBoardingDates = form => Boolean(form.boarding_effective_from || form.boarding_effective_through);
  const showBoardingDates = form => showsBoardingTerm(form) || hasBoardingDates(form);
  const boardingDraftMessage = form => {
    if (!hasBoardingDates(form) || showsBoardingTerm(form)) return null;
    return boardingTermsOn
      ? "These dates require an adult owner's boarding agreement. Restore that selection or clear both dates to continue."
      : "New fixed-term boarding offers are paused. Keep these dates for later or clear both to create an undated request.";
  };
  const listedTemplates = templates.filter((template, index) => allTemplates || index < 5 || shownTemplates.current.has(template.id));
  listedTemplates.forEach((template) => shownTemplates.current.add(template.id));

  const setStatus = async (record, status) => {
    setSavingId(record.id);
    const data = { status };
    if (status === "signed") data.signed_at = new Date().toISOString().slice(0, 10);
    try {
      await api.patch(`/feature-modules/forms-signatures/records/${record.id}`, { data });
      toast.success("Form updated");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not update form");
    } finally {
      setSavingId(null);
    }
  };

  const afterSend = async (requestId) => {
    await loadDocumentWorkflow();
    // The send's panel goes away, so focus is on the page, or still on (or inside) the request's row. Unless the
    // person has moved somewhere else meanwhile, bring it to the row.
    const row = document.getElementById(`document-request-${requestId}`);
    const active = document.activeElement;
    if (row && (!active || active === document.body || !active.isConnected || row.contains(active))) row.focus();
  };

  const archiveRecord = async (record) => {
    try {
      await api.delete(`/feature-modules/forms-signatures/records/${record.id}`);
      toast.success("Archived");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not archive form");
    }
  };

  return (
    <div data-testid="forms-signatures-page">
      <PageHeader
        eyebrow="Communication"
        title="Forms & Signatures"
        subtitle={sendingOn
          ? "Track local acknowledgement records, recipients, signature-provider readiness, and status, and send agreements for signature through DocuSign."
          : "Track local acknowledgement records, recipients, signature-provider readiness, and status without claiming live legal delivery."}
        action={
          <div className="flex items-center gap-3">
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="forms-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="forms-add">
              <Plus className="w-4 h-4" /> Add form
            </button>
          </div>
        }
      />

      <PaperworkReviewCard />

      {listsFailed && (templates.length > 0 || requests.length > 0) && <p role="alert" className="mb-4 text-sm">These lists couldn't be refreshed, so they may be out of date.</p>}
      <Card hover={false} className="mb-6 border-equine-lilac/30 bg-equine-lilac/5">
        <div className="flex items-start gap-3">
          <FileSignature className="w-4 h-4 text-equine-lilac mt-0.5 flex-shrink-0" />
          <div className="text-sm text-equine-inkMuted leading-relaxed">
            Signature providers use a hybrid model: legal signatures route to a third-party provider, while lower-risk acknowledgements stay internal.
            {providerReadiness?.legal_signature_provider && (
              <span className="block mt-2">
                {providerReadiness.legal_signature_provider.label}:{" "}
                <span className="font-semibold text-equine-ink">
                  {providerReadiness.legal_signature_provider.configured ? "credentials ready" : "credentials needed"}
                </span>
                . Envelope sending appears only after the signature provider is enabled for this account.
              </span>
            )}
          </div>
        </div>
      </Card>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-5 mb-6" data-testid="document-workflow-foundation">
        <Card hover={false}>
          <div className="flex items-start justify-between gap-4 mb-4">
            <div>
              <div className="label-eyebrow-muted mb-1">Local template registry</div>
              <div className="font-display text-2xl text-equine-ink">Document templates</div>
              <div className="text-sm text-equine-inkMuted mt-1">
                {sendingOn
                  ? "A template's stored agreement text is what a request sends for signature. Provider template IDs are kept as a reference only."
                  : "Local setup only. Provider template IDs may be stored, but no envelope is sent."}
              </div>
            </div>
            <button onClick={() => setTemplateOpen(true)} className="btn-secondary inline-flex items-center gap-2" data-testid="document-template-add">
              <Plus className="w-4 h-4" /> Template
            </button>
          </div>
          {templates.length === 0 ? (
            listsCurrent && <div className="text-sm text-equine-inkMuted py-4">No document templates registered yet.</div>
          ) : (
            <div className="space-y-3">
              {listedTemplates.map((template) => (
                <div key={template.id} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-3">
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="font-medium text-equine-ink truncate">{template.display_name}</div>
                      <div className="text-sm text-equine-inkMuted truncate">{template.document_type} · {template.workflow_kind}</div>
                    </div>
                    <StatusPill tone="neutral">{template.status}</StatusPill>
                  </div>
                  {/* FF-30-R001 PR A: whether it may be issued, in words (only with approved_template_issuance on). */}
                  {template.approval?.message && <p className="mt-2 text-sm text-equine-ink">{template.approval.message}</p>}
                  <AgreementTextCard template={template} refreshKey={textsKey} />
                </div>
              ))}
              {listedTemplates.length < templates.length && (
                <button type="button" className="underline min-h-11" onClick={() => setAllTemplates(true)}>Show all {templates.length} templates</button>
              )}
            </div>
          )}
        </Card>

        <Card hover={false}>
          <div className="flex items-start justify-between gap-4 mb-4">
            <div>
              <div className="label-eyebrow-muted mb-1">Soft-warning request tracking</div>
              <div className="font-display text-2xl text-equine-ink">Document requests</div>
              <div className="text-sm text-equine-inkMuted mt-1">
                {sendingOn
                  ? "Creates requests and signer-role requirements. An agreement can then be sent for signature: DocuSign emails each signer their own link to sign, and EquineSync never creates one."
                  : "Creates local requests and signer-role requirements only. No signing link is generated."}
              </div>
              {sendMode && !sendingOn && (
                <div className="text-sm text-equine-inkMuted mt-1" data-testid="docusign-send-unavailable">Sending for signature isn't set up here yet.</div>
              )}
              {requestDisabled && (
                <p id={requestExplanationId} role="status" className="mt-2 text-sm text-equine-inkMuted">
                  {requestExplanation}
                </p>
              )}
            </div>
            <button
              onClick={() => setRequestOpen(true)}
              disabled={requestDisabled}
              aria-describedby={requestDisabled ? requestExplanationId : undefined}
              className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50"
              data-testid="document-request-add"
            >
              <Plus className="w-4 h-4" /> Request
            </button>
          </div>
          {requests.length === 0 ? (
            listsCurrent && <div className="text-sm text-equine-inkMuted py-4">No document requests created yet.</div>
          ) : (
            <div className="space-y-3">
              {(allRequests ? requests : requests.slice(0, 5)).map((request) => {
                const actions = sendActions(request, sendMode, boardingTermsOn);
                return <div key={request.id} id={`document-request-${request.id}`} tabIndex={-1} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-3 focus:outline-none focus-visible:ring-2 focus-visible:ring-equine-ink">
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="font-medium text-equine-ink truncate">{request.display_name}</div>
                      <div className="text-sm text-equine-inkMuted truncate">
                        {request.minor_status || "unknown"} · {request.required_signer_count || 0} required signer(s)
                      </div>
                      {request.purpose && <div className="text-sm text-equine-ink break-words">Purpose: {request.purpose}</div>}
                      {request.due_at && <div className="text-sm text-equine-inkMuted">Due {fmtDate(request.due_at)}</div>}
                    </div>
                    <StatusPill tone="warning">{request.status}</StatusPill>
                  </div>
                  <SignedCopyStatus doc={request} side="staff" />
                  <SignedCopyFooting doc={request} />
                  <DocuSignSendAction request={request} actions={actions} mode={sendMode?.mode} boardingTermsOn={boardingTermsOn}
                    sending={sendingRequests.has(request.id)} onSendingChange={setRequestSending} onSent={afterSend}
                    listVersion={listVersion} onUnconfirmed={loadDocumentWorkflow} listsCurrent={listsCurrent}
                    choicesSettled={!documentSetup.pending && (Boolean(documentSetup.failure) || modeRead?.version === listVersion)} />
                  <AcknowledgementOffer request={request} enabled={acknowledgementsOn} onOffered={loadDocumentWorkflow} />
                  <AgreementAmendments request={request} enabled={amendmentsOn} onChanged={loadDocumentWorkflow}
                    refreshKey={listVersion} />
                  {copiesNotSent(request) > 0 && (
                    <div role="status" className="mt-2 text-sm text-equine-clay">
                      {`Sent to ${request.guardian_copies.sent} guardian${request.guardian_copies.sent === 1 ? "" : "s"}. `
                        + `${copiesNotSent(request)} guardian${copiesNotSent(request) === 1 ? "'s copy" : "s' copies"} couldn't be sent.`}
                    </div>
                  )}
                </div>;
              })}
              {requests.length > 5 && !allRequests && (
                <button type="button" className="underline min-h-11" onClick={() => setAllRequests(true)}>Show all {requests.length} requests</button>
              )}
            </div>
          )}
        </Card>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        {STATUSES.map((status) => (
          <Card key={status} hover={false} className="p-4">
            <div className="label-eyebrow-muted mb-2 capitalize">{status}</div>
            <div className="flex items-end justify-between gap-3">
              <div className="font-display text-4xl text-equine-ink leading-none">{stats[status]}</div>
              <StatusPill tone={STATUS_TONE[status]}>{DISPLAY_LABELS[status] || status}</StatusPill>
            </div>
          </Card>
        ))}
      </div>

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading forms…</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Forms unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : records.length === 0 ? (
        <Empty>
          <PenLine strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No forms tracked</div>
          <div className="text-sm text-equine-inkMuted mb-4">Add a waiver, release, boarding document, or signature request.</div>
          <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="forms-empty-add">
            <Plus className="w-4 h-4" /> Add first form
          </button>
        </Empty>
      ) : (
        <Card hover={false} data-testid="forms-list">
          <div className="space-y-3">
            {records.map((record) => {
              const data = record.data || {};
              const status = data.status || "draft";
              return (
                <div key={record.id} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4" aria-busy={savingId === record.id} data-testid={`form-row-${record.id}`}>
                  <div className="flex flex-col lg:flex-row lg:items-center gap-4">
                    <div className="flex-1 min-w-0">
                      <div className="font-display text-2xl text-equine-ink truncate">{data.form_name}</div>
                      <div className="text-sm text-equine-inkMuted">
                        {data.recipient_name || "Recipient TBD"} · {(data.signature_provider || "internal").replace(/_/g, " ")}
                      </div>
                      {data.signed_at && <div className="text-sm text-equine-ink mt-1">Signed {fmtDate(data.signed_at)}</div>}
                    </div>
                    <StatusPill tone={STATUS_TONE[status]}>{DISPLAY_LABELS[status] || status}</StatusPill>
                    <div className="flex flex-wrap items-center gap-2">
                      {status === "draft" && <button type="button" onClick={() => setStatus(record, "sent")} className="btn-secondary text-sm py-2 px-4">Mark ready locally</button>}
                      {status === "sent" && <button type="button" onClick={() => setStatus(record, "signed")} className="btn-primary text-sm py-2 px-4">Record acknowledgement</button>}
                      {status !== "expired" && status !== "signed" && <button type="button" onClick={() => setStatus(record, "expired")} className="btn-secondary text-sm py-2 px-4">Expire</button>}
                      <button type="button" onClick={() => archiveRecord(record)} className="text-sm text-equine-clay hover:text-equine-ink px-2">Archive</button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add form"
        eyebrow="Communication"
        fields={ADD_FIELDS}
        endpoint="/feature-modules/forms-signatures/records"
        initialValues={{ status: "draft", signature_provider: "internal" }}
        transform={(form) => ({ data: form })}
        submitLabel="Save form"
        testidPrefix="forms-add"
        onCreated={load}
      />
      <QuickAddSheet
        open={templateOpen}
        onClose={() => setTemplateOpen(false)}
        title="Register document template"
        eyebrow="Documents"
        fields={[
          { key: "document_type", label: "Document type", kind: "select", opts: documentTypeOptions, required: true, full: true },
          { key: "provider_template_id", label: "Provider template ID", placeholder: "Optional local reference", full: true },
          { key: "version", label: "Version", type: "number" },
          { key: "status", label: "Status", kind: "select", opts: TEMPLATE_STATUS },
        ]}
        endpoint="/document-signatures/templates"
        initialValues={{ version: 1, status: "draft" }}
        submitLabel="Save template"
        testidPrefix="document-template-add"
        onCreated={loadDocumentWorkflow}
      />
      <QuickAddSheet
        open={requestOpen}
        onClose={() => setRequestOpen(false)}
        title="Create document request"
        eyebrow="Documents"
        fields={[
          { key: "template_id", label: "Template", kind: "select", opts: templateOptions, required: true, full: true },
          { key: "authorization_horse_id", label: "Horse", kind: "select", opts: horseOptions, full: true, showWhen: namesHorse },
          { key: "subject_user_id", label: "Subject user ID", placeholder: "Optional when using student profile", full: true },
          { key: "subject_student_profile_id", label: "Student profile ID", placeholder: "Optional when using user ID", full: true },
          { key: "minor_status", label: "Minor status", kind: "select", opts: MINOR_STATUSES },
          { key: "guardian_user_ids", label: "Guardian user IDs", placeholder: "Comma-separated, if required", full: true },
          { key: "facility_countersigner_user_id", label: "Facility countersigner", placeholder: "Optional user ID", full: true },
          { key: "boarding_effective_from", label: "Boarding effective date (adult horse owner)", type: "date", showWhen: showBoardingDates },
          { key: "boarding_effective_through", label: "Boarding end date (no continuation)", type: "date", showWhen: showBoardingDates },
          { key: "expires_at", label: "Expires at", type: "date" },
          ...(contextsOn ? [
            { key: "purpose", label: "Purpose (shown to the signer)", placeholder: "Why the barn needs this, 200 characters at most", full: true },
            { key: "due_at", label: "Due by (not the expiry)", type: "date" },
          ] : []),
          { key: "note", label: "Private note present", rows: 2, full: true },
        ]}
        endpoint="/document-signatures/requests"
        initialValues={{ minor_status: "unknown" }}
        submissionBlockReason={boardingDraftMessage}
        transform={draft => {
          const { purpose, due_at, boarding_effective_from, boarding_effective_through, authorization_horse_id,
            ...form } = draft;
          return {
            ...form,
            ...(namesHorse(draft) && authorization_horse_id ? { authorization_horse_id } : {}),
            ...(hasBoardingDates(draft) ? {
              boarding_term: { effective_from: boarding_effective_from, effective_through: boarding_effective_through,
                continuation: "none" },
            } : {}),
            ...(contextsOn ? { purpose, due_at } : {}),
            guardian_user_ids: String(form.guardian_user_ids || "").split(",").map(item => item.trim()).filter(Boolean),
          };
        }}
        submitLabel="Create request"
        testidPrefix="document-request-add"
        onCreated={loadDocumentWorkflow}
      />
    </div>
  );
}
