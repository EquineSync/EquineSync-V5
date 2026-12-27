import React, { useCallback, useEffect, useState, useRef } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, CalendarDays, Download, FileSpreadsheet, FileText, HeartPulse, RefreshCw, Stethoscope, Users } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, activeBarn } from "../../lib/api";
import { DOCUMENT_UPLOAD, documentFileProblem, documentUploadHint, storedFileFacts } from "../../lib/uploadLimits";
import { Card, PageHeader, SectionEyebrow, Stat, StatusPill } from "../../components/Primitives";
import LastSyncedBadge from "../../components/today/LastSyncedBadge";
import TrustWorkflowPanel from "../../components/TrustWorkflowPanel";
import ProviderAccessPanel from "../../components/ProviderAccessPanel";
import ProviderSuccessionPanel from "../../components/ProviderSuccessionPanel";
import ProviderCredentialsCard from "./ProviderCredentialsCard";
import ProviderServicesSection from "../providerServices/ProviderServicesSection";
import ProviderVisitsPointer from "./ProviderVisitsPointer";
import { ProviderCheckoutScope, ProviderPlanLink, showsPlanLink } from "../../components/ProviderPlanOffer";
import ProviderVisitPrepCard from "./ProviderVisitPrepCard";
import SharedListingCard, { ShareFromLink, SharedListingDraft } from "../directory/SharedListing";
import ProviderDocumentHandoffsCard from "./ProviderDocumentHandoffsCard";
import ProviderTemporaryRequests from "./ProviderTemporaryRequests";
import ProviderLocationRoster from "../../components/ProviderLocationRoster";
import ConnectStatusPanel from "../../components/ConnectStatusPanel";
import {useInputRecovery} from "../../context/InputRecoveryContext";
import {useAuth} from "../../context/AuthContext";
import useWorkspaceEditor from "../../hooks/useWorkspaceEditor";
import usePrivateAttachments from "../../hooks/usePrivateAttachments";
import {useOperationalContext} from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "../../components/onboarding/OperationalRecoveryStatus";
import {openProtectedFile} from "../../lib/openProtectedFile";
import HorseDocumentsSection from "../../components/HorseDocumentsSection";
import DocumentRemovalConfirm from "../../components/DocumentRemovalConfirm";
import { removedToast } from "../../lib/documentRemoval";
import { readFailure } from "../../lib/readFailure";
import { readRefusal } from "../../lib/refusalDetail";
import { useTemporaryRequestsAvailable } from "../../lib/serviceRequestCapabilities";
import ReadProblem, { ReadRows } from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import { CorrectionLabel } from "../../components/ClinicalCorrection";
import ProviderDirectoryListingCard from "../directory/ProviderDirectoryListingCard";
import { ProviderServicePlansLink } from "../servicePlans/ServicePlanLinks";

const labelFor = (value) => String(value || "").replace(/_/g, " ");

export default function ServiceProviderDashboard() {const {user}=useAuth();return <ProviderWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id,user?.role])}/>;}
function ProviderWorkspace() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState(null);
  const temporaryRequests = useTemporaryRequestsAvailable();

  const scope=useOperationalContext(()=>{setData(null);setLastSyncedAt(null);setError(null);});
  const {capture,requestConfig}=scope;
  const load = useCallback(async () => {
    const current=capture();
    setRefreshing(true);
    setError(null);
    try {
      const response = await api.get("/service-provider/operating-center",requestConfig);
      if(!current())return;
      setData(response.data);
      setLastSyncedAt(new Date());
    } catch (err) {
      if(current())setError(err?.response?.data?.detail || "Could not load Home.");
    } finally {
      if(current())setRefreshing(false);
    }
  }, [capture,requestConfig]);

  useEffect(() => { load(); }, [load]);

  if (error) {
    return (
      <div className="max-w-6xl mx-auto pb-20 lg:pb-8" data-testid="dashboard-service-provider">
        <PageHeader
          eyebrow="Provider Home"
          title="Home"
          subtitle="Shared horses and visit context appear only after explicit facility grants."
          action={<RefreshButton onClick={load} refreshing={refreshing} />}
        />
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Home unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      </div>
    );
  }

  const counts = data?.counts || {};
  const providerName = data?.provider?.name || "Provider";
  // The Provider plan (founder decision 8 Sep 2026; one paid Provider plan since FD-2026-09-28-38, though the API field
  // is still entitlements.premium): the API reports each capability as granted / locked / disabled_pending_verification.
  // Only "granted" unlocks anything here; the route enforces the same rule.
  const entitlements = data?.entitlements || {};
  const capabilities = entitlements.capabilities || {};
  const notesGranted = capabilities.client_notes === "granted";
  const reportingState = capabilities.advanced_reporting || "locked";
  const documentsState = capabilities.document_uploads || "locked";
  const messagingState = capabilities.messaging || "locked";
  const clientInvitesState = capabilities.client_invites || "locked";
  const careRemindersState = capabilities.care_reminders || "locked";
  const recurringInvoicesState = capabilities.recurring_invoices || "locked";
  const brandedInvoicesState = capabilities.branded_invoices || "locked";
  const onProviderPlan = Boolean(entitlements.premium);

  return (
    <ProviderCheckoutScope>
    <div className="max-w-6xl mx-auto pb-20 lg:pb-8" data-testid="dashboard-service-provider">
      <PageHeader
        eyebrow={`Provider, ${providerName}`}
        title="Home"
        subtitle="Grant-scoped horses, care records, and visit-note context for this provider account, limited to facility-approved access."
        action={
          <div className="flex items-center gap-2 flex-wrap justify-end">
            <LastSyncedBadge at={lastSyncedAt} onRefresh={load} refreshing={refreshing} verb="Updated" tone="secondary" />
            {data?.handovers_enabled && (
              <Link to="/service-provider/horses" className="btn-secondary inline-flex items-center gap-2" data-testid="provider-horses-link">
                Horse records
              </Link>
            )}
            {data?.recommendations_enabled && (
              <Link to="/service-provider/recommendations" className="btn-secondary inline-flex items-center gap-2" data-testid="provider-recommendations-link">
                Recommendations
              </Link>
            )}
            {/* FF-46-R006: shown once the plans read answers (404 while service_plans is off). */}
            <ProviderServicePlansLink />
            <Link to="/service-provider/invoices" className="btn-primary inline-flex items-center gap-2" data-testid="provider-invoices-link">
              Invoices
            </Link>
            <RefreshButton onClick={load} refreshing={refreshing} />
          </div>
        }
      />

      {!data ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading provider work...</div></Card>
      ) : (
        <>
          <TrustWorkflowPanel roleKey="serviceProvider" testid="provider-north-star" />

          <ProviderAccessPanel />

          {data?.handovers_enabled && <ProviderSuccessionPanel />}

          <ConnectStatusPanel surface="provider" testid="provider-connect-status" />

          <div className="grid grid-cols-2 lg:grid-cols-5 gap-5 mb-10">
            <Stat label="Active Grants" value={counts.active_grants || 0} caption="Explicit horse access" icon={Stethoscope} testid="provider-stat-grants" />
            <Stat label="Shared Horses" value={counts.shared_horses || 0} caption="Grant-scoped only" icon={HeartPulse} testid="provider-stat-horses" />
            <Stat label="Vet Records" value={counts.recent_vet_records || 0} caption="Provider-safe context" icon={Stethoscope} testid="provider-stat-vet" />
            <Stat label="Farrier Records" value={counts.recent_farrier_records || 0} caption="Provider-safe context" icon={CalendarDays} testid="provider-stat-farrier" />
            <Stat label="Visit Notes" value={counts.visit_notes || 0} caption="Provider-authored" icon={FileText} testid="provider-stat-notes" />
          </div>

          <ProviderVisitsPointer />
          {/* FF-26-R001: every horse shared with this provider, by where it is now (nothing shows where the switch is off). */}
          <ProviderLocationRoster />
          {/* FF-46-R005: approved requests naming this provider (nothing shows where the switch is off). */}
          {temporaryRequests && <ProviderTemporaryRequests key={lastSyncedAt?.getTime()} />}

          <SectionEyebrow>Shared Context</SectionEyebrow>
          <div className="grid grid-cols-1 xl:grid-cols-3 gap-6 mb-10">
            <Panel
              title="Shared Horses"
              icon={HeartPulse}
              empty="Horses you are given access to will appear here, with only the records shared with you."
              rows={data.shared_horses || []}
              render={(horse) => (
                <div>
                  <div className="text-equine-ink font-display text-xl leading-tight">{horse.name}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">
                    {[horse.status, horse.discipline, horse.breed].filter(Boolean).map(labelFor).join(" - ") || "Horse context"}
                  </div>
                  {horse.allergies?.length > 0 && <div className="text-sm text-equine-clay mt-2">Allergies: {horse.allergies.join(", ")}</div>}
                </div>
              )}
            />
            <Panel
              title="Vet Records"
              icon={Stethoscope}
              empty="Relevant vet records will appear here after the facility shares care context."
              rows={data.recent_vet_records || []}
              render={(row) => (
                <div>
                  {/* FF-06-R008-A condition 3: a provider sees the label, never the history's people or reasons. */}
                  <div className="text-equine-ink font-display text-xl leading-tight">{row.title || "Vet record"}<CorrectionLabel row={row} /></div>
                  <div className="text-sm text-equine-inkMuted mt-1">{fmtDate(row.date)}{row.vet_name ? ` - ${row.vet_name}` : ""}</div>
                  {row.type && <div className="mt-2"><StatusPill tone="neutral">{labelFor(row.type)}</StatusPill></div>}
                </div>
              )}
            />
            <Panel
              title="Farrier Records"
              icon={CalendarDays}
              empty="Relevant farrier history will appear here after the facility shares care context."
              rows={data.recent_farrier_records || []}
              render={(row) => (
                <div>
                  <div className="text-equine-ink font-display text-xl leading-tight">{row.farrier_name || "Farrier visit"}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">{fmtDate(row.date)}{row.next_visit_due ? ` - next ${fmtDate(row.next_visit_due)}` : ""}</div>
                  {row.shoes_on?.length > 0 && <div className="text-sm text-equine-inkMuted mt-2">{row.shoes_on.join(", ")}</div>}
                </div>
              )}
            />
          </div>

          <div className="flex items-center justify-between gap-3 flex-wrap mb-3" data-testid="provider-plan-row">
            <SectionEyebrow>Provider Notes</SectionEyebrow>
            <StatusPill tone={onProviderPlan ? "success" : "neutral"} testid="provider-plan-pill">
              {onProviderPlan ? "Provider plan" : "Invited access"}
            </StatusPill>
          </div>
          {!notesGranted && (
            <div
              className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 mb-4 text-sm text-equine-inkMuted"
              data-testid="provider-notes-locked"
            >
              Visit notes and client notes are part of the Provider plan. Existing notes stay visible to the facility.
              {showsPlanLink(capabilities.client_notes || "locked") && (
                <ProviderPlanLink testid="provider-notes-plan-link" lead="Upgrade on My Membership to author notes on the horses you hold grants for." />
              )}
            </div>
          )}
          <ProviderReportsCard state={reportingState} />

          <ProviderDocumentsCard state={documentsState} horses={data.shared_horses || []} />
          {/* FF-26-R006: handing documents to named people. Without the plan only handoffs already made show, to
              withdraw them; nothing shows where the switch is off. */}
          <ProviderDocumentHandoffsCard granted={documentsState === "granted"} messagingGranted={messagingState === "granted"}
            horses={data.shared_horses || []} />
          <HorseCertificatesCard horses={data.shared_horses || []} />
          <ProviderCredentialsCard />
          <ProviderServicesSection />
          <ProviderClientsCard state={clientInvitesState} />
          <ProviderCareRemindersCard state={careRemindersState} horses={data.shared_horses || []} />
          {/* FF-26-R004: "Before the visit" lists (nothing shows without the plan, or where the switch is off). */}
          <ProviderVisitPrepCard granted={notesGranted} messagingGranted={messagingState === "granted"} horses={data.shared_horses || []} />
          <Card hover={false} className="mb-10" data-testid="provider-recurring-invoices-pointer" data-recurring-invoices-state={recurringInvoicesState}>
            <div className="flex items-center justify-between gap-3 flex-wrap">
              <div>
                <h2 className="font-display text-2xl text-equine-ink">Invoice Tools</h2>
                <p className="text-sm text-equine-inkMuted mt-1" data-branded-invoices-state={brandedInvoicesState}>{recurringInvoicesState === "granted"
                  ? "Bill a client on a monthly or weekly schedule, have unpaid invoices reminded under your name, and put your business name and logo on every invoice. Managed on your Invoices page."
                  : "Recurring invoices, automatic payment reminders and branded invoices are part of the Provider plan."}</p>
              </div>
              <Link to="/service-provider/invoices" className="btn-secondary text-sm" data-testid="provider-recurring-invoices-link">Open invoices</Link>
            </div>
          </Card>
          <ProviderDirectoryListingCard />
          <ProviderMessagesCard state={messagingState} horses={data.shared_horses || []} />

          <Panel
            title="Recent Visit Notes"
            icon={FileText}
            empty={notesGranted
              ? "Visit notes you author will appear here, for you and everyone the horse's records are shared with."
              : "No visit notes yet. Authoring notes requires the Provider plan."}
            rows={data.visit_notes || []}
            wide
            render={(row) => (
              <div className="flex items-start justify-between gap-4">
                <div>
                  <div className="text-equine-ink font-display text-xl leading-tight">{row.title}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">{labelFor(row.category)} - {fmtDate(row.visit_date || row.created_at)}</div>
                </div>
                {row.follow_up_due && <StatusPill tone="warning">Follow-up {fmtDate(row.follow_up_due)}</StatusPill>}
              </div>
            )}
          />
        </>
      )}
    </div>
    </ProviderCheckoutScope>
  );
}

// Advanced reporting: the second verified Provider plan
// capability. The families come from GET /service-provider/reports; the
// export route is gated server-side, so a locked state here is a courtesy,
// not the enforcement. Files are minted by the backend and saved as blobs.
const downloadBlob = (content, filename, type) => {
  const blob = content instanceof Blob ? content : new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

const filenameFromDisposition = (headers, fallback) => {
  const raw = headers?.["content-disposition"] || "";
  const match = /filename="?([^";]+)"?/i.exec(raw);
  return match ? match[1] : fallback;
};

// FF-26-R006: what a refused card action says. A page opened while the plan was on is refused premium_required once it
// lapses, and the server's sentence for that names "Service Provider Premium", so the card says its own locked sentence
// instead. A premium_required refusal that names no plan (the capability is not yet available to any plan) keeps its own
// words. Anything else: the route's sentence, then the refusal's message, then the action's own fallback. readRefusal
// reads a file response's body too (the report export asks for a Blob).
async function refusalWords(err, copy, fallback) {
  const { sentence, code, message } = await readRefusal(err);
  if (code === "premium_required") return message && !/premium/i.test(message) ? message : copy.locked;
  return sentence || message || fallback;
}

const REPORTING_COPY = {
  granted: null,
  locked: "Provider reports are part of the Provider plan.",
  upgrade: "Upgrade on My Membership to download your invoices, visit notes, care records, and grants as Excel or PDF files.",
  disabled_pending_verification: "Provider reports are not yet available.",
};

export const ProviderReportsCard = ({ state }) => {
  const [families, setFamilies] = useState([]);
  const [busy, setBusy] = useState(null);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const granted = state === "granted";
  // FF-01-R006: "loading", "answered", or why the read didn't answer; a failure is never shown as loading for ever.
  // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 is "signedOut", the sign-in has ended. The card then says to
  // sign in again, with no families, no "could not be loaded" and no Try again.
  const [familiesRead, setFamiliesRead] = useState("loading");
  const [familiesAttempt, setFamiliesAttempt] = useState(0);
  const {capture,requestConfig}=useOperationalContext(()=>{setFamilies([]);setFamiliesRead("loading");});

  useEffect(() => {
    let live=true;   // only the latest attempt's answer counts
    const current=capture();
    setFamiliesRead("loading");
    api.get("/service-provider/reports",requestConfig)
      .then((r) => {if(live&&current()){setFamilies(r.data?.items || []);setFamiliesRead("answered");}})
      .catch((err) => {if(live&&current()){setFamilies([]);setFamiliesRead(readFailure(err));}});
    return () => { live=false; };
  }, [capture,requestConfig,familiesAttempt]);

  const exportFamily = async (family, format) => {
    const current=capture();
    const key = `${family.key}:${format}`;
    setBusy(key);
    try {
      const filters = { ...(startDate ? { start_date: startDate } : {}), ...(endDate ? { end_date: endDate } : {}) };
      const r = await api.post(`/service-provider/reports/${family.key}/export`, { format, ...(Object.keys(filters).length ? { filters } : {}) }, {...requestConfig, responseType: "blob" });
      if(!current())return;
      const filename = filenameFromDisposition(r.headers, `${family.key}-report.${format}`);
      downloadBlob(r.data, filename, r.headers?.["content-type"] || "application/octet-stream");
      toast.success(`${family.label} ${format.toUpperCase()} downloaded.${r.headers?.["x-equinesync-coverage"] === "partial_due_to_source_cap" ? " Partial report: up to 2,000 matching records per source. Narrow the date range for a more specific selection." : " Review file context for selection and coverage."}`);
    } catch (err) {
      const words = await refusalWords(err, REPORTING_COPY, `Could not export the ${family.label} report`);
      if(current())toast.error(words);
    } finally {
      if(current())setBusy(null);
    }
  };

  return (
    <Card hover={false} className="mb-10" data-testid="provider-reports" data-reporting-state={state}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <FileSpreadsheet className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Provider Reports</h2>
        </div>
        <StatusPill tone={granted ? "success" : "neutral"} testid="provider-reports-pill">
          {granted ? "Included in the Provider plan" : labelFor(state)}
        </StatusPill>
      </div>
      {granted && <div>
        <label>Report start date <input type="date" value={startDate} disabled={Boolean(busy)} onChange={(event) => setStartDate(event.target.value)} /></label>
        <label>Report end date <input type="date" value={endDate} disabled={Boolean(busy)} onChange={(event) => setEndDate(event.target.value)} /></label>
        <p>Dates follow each report's recorded date. The horse roster is not date filtered.</p>
      </div>}
      {!granted && (
        <div
          className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 text-sm text-equine-inkMuted"
          data-testid="provider-reports-locked"
        >
          {REPORTING_COPY[state] || REPORTING_COPY.locked}
          {showsPlanLink(state) && <ProviderPlanLink testid="provider-reports-plan-link" lead={REPORTING_COPY.upgrade} />}
        </div>
      )}
      {granted && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {families.map((family) => (
            <div key={family.key} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`provider-report-${family.key}`}>
              <div className="text-equine-ink font-display text-xl leading-tight">{family.label}</div>
              <div className="text-sm text-equine-inkMuted mt-1">{family.description}</div>
              <div className="flex items-center gap-2 mt-3">
                <button type="button" onClick={() => exportFamily(family, "xlsx")} disabled={Boolean(busy)} className="btn-secondary text-sm inline-flex items-center gap-1 disabled:opacity-50" data-testid={`provider-report-${family.key}-xlsx`}>
                  <FileSpreadsheet className="w-3.5 h-3.5" /> {busy === `${family.key}:xlsx` ? "Generating" : "Excel file"}
                </button>
                <button type="button" onClick={() => exportFamily(family, "pdf")} disabled={Boolean(busy)} className="btn-secondary text-sm inline-flex items-center gap-1 disabled:opacity-50" data-testid={`provider-report-${family.key}-pdf`}>
                  <Download className="w-3.5 h-3.5" /> {busy === `${family.key}:pdf` ? "Generating" : "PDF file"}
                </button>
              </div>
            </div>
          ))}
          {familiesRead === "loading" && <div className="text-sm text-equine-inkMuted">Loading report families...</div>}
          {(familiesRead === "failed" || familiesRead === "refused") && <ReadProblem kind={familiesRead} what="Report families" testid="provider-reports" onRetry={() => setFamiliesAttempt((n) => n + 1)} />}
          {familiesRead === "signedOut" && <SignInAgain testid="provider-reports" />}
          {familiesRead === "answered" && families.length === 0 && <div className="text-sm text-equine-inkMuted" data-testid="provider-reports-empty">No report families are available to you yet.</div>}
        </div>
      )}
    </Card>
  );
};

// Document uploads: behind the document_uploads capability, verified on
// 19 Sep 2026 after the Gate D bucket proof. Providers on the Provider plan are granted,
// free-plan providers see the locked copy, and the disabled copy remains
// for any build where the capability is pulled from the verified set. Once
// granted, original bytes are retained privately before an explicit,
// receipt-backed attachment creates the official provider document.
const DOCUMENTS_COPY = {
  granted: null,
  locked: "Provider document uploads are part of the Provider plan.",
  upgrade: "Upgrade on My Membership to attach reports and results to the horses you hold grants for.",
  disabled_pending_verification: "Provider document uploads are not yet available.",
};

const DOCUMENT_KIND_LABEL = {
  vet_report: "Vet report", farrier_report: "Farrier report", lab_result: "Lab result",
  treatment_plan: "Treatment plan", invoice_attachment: "Invoice attachment", other: "Other",
};

// G1 A8 (FD-2026-09-09-17, RF13): Provider plan messaging, grant- and ID-scoped. A
// provider writes only about a granted horse, only to its owner, trainer or
// the barn's admin and managers; delivery is in-app until the founder enables
// email or SMS, and the card says so.
const MESSAGING_COPY = {
  locked: "Messaging with a horse's owner and barn staff is part of the Provider plan.",
  upgrade: "Upgrade on My Membership to write about the horses you hold grants for.",
  disabled_pending_verification: "Provider messaging is not yet available.",
};

// FD-2026-09-28-38 item 3, Phase A: a provider on the Provider plan adds a client
// by email. The owner approves in their portal, choosing which horses; the
// resulting grants appear in Shared Horses. Nothing is shared until they approve.
// P2 (lead, 12 Nov 2026): until the owner approves, a row shows only the address the provider typed. The server
// sends no name, account or delivery result, so the row and the toast read the same for every address.
const CLIENTS_COPY = {
  locked: "Adding clients by email is part of the Provider plan.",
  upgrade: "Upgrade on My Membership to request access to a client's horses.",
  disabled_pending_verification: "Client invites are not yet available.",
};
const REQUEST_TONE = { pending: "warning", approved: "success", declined: "neutral", cancelled: "neutral", expired: "neutral" };

// FF-01-R006: a list says what its read did. `answered` is true only once the server answered, so the empty line never
// stands in for a failed or pending read. A failed refresh keeps the last rows (marked stale); a refusal takes them away.
// Only the latest read counts (`latest`), so an older answer can't undo a newer refusal. Losing the capability, or a
// context lock, forgets everything shown.
// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended (`failed` is "signedOut"). Like a
// refusal it takes the rows away; each card then says to sign in again where its list is, with no "could not be loaded"
// and no Try again.
function useProviderRows(granted,url,select=value=>value){
 const [items,setItems]=useState([]),[answered,setAnswered]=useState(false),[failed,setFailed]=useState(null),[pending,setPending]=useState(false);const latest=useRef(0);
 const forget=useCallback(()=>{latest.current+=1;setItems([]);setAnswered(false);setFailed(null);setPending(false);},[]);
 const scope=useOperationalContext(forget);const {capture,requestConfig}=scope;const selector=useRef(select);selector.current=select;
 const load=useCallback(async()=>{if(!granted){forget();return;}const seq=++latest.current;const current=capture();const mine=()=>current()&&seq===latest.current;setPending(true);try{const {data}=await api.get(url,requestConfig);if(mine()){setItems(selector.current(data));setAnswered(true);setFailed(null);setPending(false);}}catch(err){if(!mine())return;const kind=readFailure(err);setFailed(kind);setPending(false);if(kind==="refused"||kind==="signedOut"){setItems([]);setAnswered(false);}}},[granted,url,capture,requestConfig,forget]);
 useEffect(()=>{load();},[load]);return {items,answered,failed,pending,load,scope};
}
const ProviderClientsCard = ({ state }) => {
  const granted = state === "granted";
  const rows=useProviderRows(granted,"/service-provider/client-requests",value=>Array.isArray(value)?value:[]);const {items,load,scope}=rows;
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("");
  const editor=useWorkspaceEditor({adapter:"provider_client_editor",subjectId:"provider-dashboard",enabled:granted,form:{email,message},setForm:value=>{setEmail(value.email||"");setMessage(value.message||"");},emptyForm:{email:"",message:""},label:"Provider client request",onSuccess:()=>{toast.success("Request saved. Nothing is shared until the client approves.");load();}});
  const busy=editor.busy,notice=editor.error;
  const submit=async event=>{event.preventDefault();await editor.execute("create",{email:email.trim(),message:message.trim()||null});};

  const cancel = async (id) => {
    const current=scope.capture();
    try {
      await api.post(`/service-provider/client-requests/${id}/cancel`,{},scope.requestConfig);
      if(current())load();
    } catch (err) {
      const words = await refusalWords(err, CLIENTS_COPY, "Could not cancel the request.");
      if(current())toast.error(words);
    }
  };

  return (
    <Card hover={false} className="mb-10" data-testid="provider-clients" data-client-invites-state={state}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <Users className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Clients</h2>
        </div>
        <StatusPill tone={granted ? "success" : "neutral"} testid="provider-clients-pill">
          {granted ? "Included in the Provider plan" : labelFor(state)}
        </StatusPill>
      </div>
      {!granted && (
        <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 text-sm text-equine-inkMuted" data-testid="provider-clients-locked">
          {CLIENTS_COPY[state] || CLIENTS_COPY.locked}
          {showsPlanLink(state) && <ProviderPlanLink testid="provider-clients-plan-link" lead={CLIENTS_COPY.upgrade} />}
        </div>
      )}
      {granted && (
        <>
          <OperationalRecoveryStatus editor={editor}/>{/* a pending action's receipt check stays, even when the list is refused */}
          {rows.failed !== "refused" && <>{/* the server refuses the create as it refused the list */}
          <p className="text-sm text-equine-inkMuted mb-3">Add a client by the email they use on EquineSync. They choose which horses to share with you; nothing is shared until they approve.</p>
          {editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4" data-testid="provider-client-request-form">
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Client's email" className="input-luxe" data-testid="provider-client-request-email" />
            <input value={message} onChange={(e) => setMessage(e.target.value)} placeholder="A note they will see (optional)" className="input-luxe" data-testid="provider-client-request-message" />
            <div><button type="submit" disabled={editor.disabled} className="btn-primary text-sm disabled:opacity-50" data-testid="provider-client-request-send">{busy ? "Sending" : "Send request"}</button></div>
          </form></fieldset></>}
          {notice && <div className="text-sm text-equine-clay mb-3" role="status" data-testid="provider-client-request-notice">{notice}</div>}
          {rows.failed === "signedOut" ? <SignInAgain testid="provider-clients-list" /> : (
          <ReadRows answered={rows.answered} failed={rows.failed} pending={rows.pending} what="Client requests" testid="provider-clients-list" onRetry={load} isEmpty={items.length === 0}
            empty={<div className="text-sm text-equine-inkMuted italic" data-testid="provider-clients-empty">No client requests yet.</div>}>
            <div className="space-y-2" data-testid="provider-client-requests">
              {items.map((row) => (
                <div key={row.id} className="flex items-center justify-between gap-3 flex-wrap rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-2.5 text-sm" data-testid={`provider-client-request-${row.id}`}>
                  <div>
                    <div className="text-equine-ink">{row.owner_name || row.owner_email}</div>
                    <div className="text-sm text-equine-inkMuted">{row.owner_email}{row.status === "approved" ? ` · ${(row.horse_ids || []).length} horse${(row.horse_ids || []).length === 1 ? "" : "s"} shared` : ""}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <StatusPill tone={REQUEST_TONE[row.status] || "neutral"}>{row.status}</StatusPill>
                    {row.status === "pending" && (
                      <button type="button" onClick={() => cancel(row.id)} className="btn-secondary text-sm !py-1 !px-2.5" data-testid={`provider-client-request-cancel-${row.id}`}>Cancel</button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </ReadRows>
          )}
        </>
      )}
    </Card>
  );
};

// FD-2026-09-28-38 item 4: care schedules per granted horse. The owner is
// reminded under the provider's name seven days before and on the due date;
// the provider sees their upcoming visits here.
const REMINDER_COPY = {
  locked: "Care reminders to your clients are part of the Provider plan.",
  upgrade: "Upgrade on My Membership to keep a schedule per horse and have owners reminded under your name.",
  disabled_pending_verification: "Care reminders are not yet available.",
};
const KIND_OPTIONS = [["farrier", "Farrier visit"], ["vaccine", "Vaccination"], ["dental", "Dental check"], ["deworming", "Deworming"], ["bodywork", "Bodywork"], ["other", "Other"]];
const DEFAULT_INTERVAL = { farrier: 42, vaccine: 365, dental: 365, deworming: 90, bodywork: 28, other: 30 };

const ProviderCareRemindersCard = ({ state, horses }) => {
  const granted = state === "granted";
  const rows=useProviderRows(granted,"/service-provider/care-schedules",value=>Array.isArray(value)?value:[]);const {items,load,scope}=rows;
  const [horseId, setHorseId] = useState("");
  const [kind, setKind] = useState("farrier");
  const [interval, setInterval] = useState(String(DEFAULT_INTERVAL.farrier));
  const [lastDate, setLastDate] = useState("");
  const editor=useWorkspaceEditor({adapter:"provider_reminder_editor",subjectId:"provider-dashboard",enabled:granted,form:{horse_id:horseId,kind,interval_days:interval,last_service_date:lastDate},setForm:value=>{setHorseId(value.horse_id||"");setKind(value.kind||"farrier");setInterval(String(value.interval_days||""));setLastDate(value.last_service_date||"");},emptyForm:{horse_id:"",kind:"farrier",interval_days:"42",last_service_date:""},label:"Provider care schedule",onSuccess:()=>{toast.success("Care schedule saved.");load();}});
  const busy=editor.busy;
  const submit=async event=>{event.preventDefault();await editor.execute("create",{horse_id:horseId,kind,interval_days:Number(interval),last_service_date:lastDate||null});};

  const serviced = async (id) => {
    const current=scope.capture();
    try { await api.post(`/service-provider/care-schedules/${id}/serviced`, {},scope.requestConfig); if(!current())return; toast.success("Marked serviced today; the next due date has moved on."); load(); }
    catch (err) { const words = await refusalWords(err, REMINDER_COPY, "Could not update the schedule."); if(current())toast.error(words); }
  };
  const remove = async (id) => {
    const current=scope.capture();
    try { await api.delete(`/service-provider/care-schedules/${id}`,scope.requestConfig); if(current())load(); }
    catch (err) { const words = await refusalWords(err, REMINDER_COPY, "Could not remove the schedule."); if(current())toast.error(words); }
  };

  const active = items.filter((s) => s.active !== false);
  return (
    <Card hover={false} className="mb-10" data-testid="provider-care-reminders" data-care-reminders-state={state}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <CalendarDays className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Care Schedules</h2>
        </div>
        <StatusPill tone={granted ? "success" : "neutral"} testid="provider-care-reminders-pill">
          {granted ? "Included in the Provider plan" : labelFor(state)}
        </StatusPill>
      </div>
      {!granted && (
        <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 text-sm text-equine-inkMuted" data-testid="provider-care-reminders-locked">
          {REMINDER_COPY[state] || REMINDER_COPY.locked}
          {showsPlanLink(state) && <ProviderPlanLink testid="provider-care-reminders-plan-link" lead={REMINDER_COPY.upgrade} />}
        </div>
      )}
      {granted && (
        <>
          <OperationalRecoveryStatus editor={editor}/>{/* a pending action's receipt check stays, even when the list is refused */}
          {rows.failed !== "refused" && <>{/* the server refuses the create as it refused the list */}
          <p className="text-sm text-equine-inkMuted mb-3">Keep a schedule for each horse you look after. The owner is reminded under your name seven days before the due date and on the day; they can mute your reminders, which never changes what you can see.</p>
          {editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4" data-testid="provider-care-schedule-form">
            <select value={horseId} onChange={(e) => setHorseId(e.target.value)} className="input-luxe" data-testid="provider-care-schedule-horse">
              <option value="">Horse</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <select value={kind} onChange={(e) => { setKind(e.target.value); setInterval(String(DEFAULT_INTERVAL[e.target.value] || 30)); }} className="input-luxe" data-testid="provider-care-schedule-kind">
              {KIND_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <input type="number" min="1" max="730" value={interval} onChange={(e) => setInterval(e.target.value)} placeholder="Every N days" className="input-luxe" data-testid="provider-care-schedule-interval" />
            <input type="date" value={lastDate} onChange={(e) => setLastDate(e.target.value)} className="input-luxe" aria-label="Last service date" data-testid="provider-care-schedule-last" />
            <div className="md:col-span-4"><button type="submit" disabled={editor.disabled} className="btn-primary text-sm disabled:opacity-50" data-testid="provider-care-schedule-save">{busy ? "Saving" : "Save schedule"}</button></div>
          </form></fieldset></>}
          {rows.failed === "signedOut" ? <SignInAgain testid="provider-care-schedules-list" /> : (
          <ReadRows answered={rows.answered} failed={rows.failed} pending={rows.pending} what="Care schedules" testid="provider-care-schedules-list" onRetry={load} isEmpty={active.length === 0}
            empty={<div className="text-sm text-equine-inkMuted italic" data-testid="provider-care-schedules-empty">No schedules yet.</div>}>
            <div className="space-y-2" data-testid="provider-care-schedules">
              {active.map((s) => (
                <div key={s.id} className="flex items-center justify-between gap-3 flex-wrap rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-2.5 text-sm" data-testid={`provider-care-schedule-${s.id}`}>
                  <div>
                    <div className="text-equine-ink">{s.horse_name} · {s.label}</div>
                    <div className="text-sm text-equine-inkMuted">Every {s.interval_days} days · {s.next_due_date ? `next due ${s.next_due_date}` : "no last service date yet"}{s.muted_by_owner ? " · owner muted reminders" : ""}</div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button type="button" onClick={() => serviced(s.id)} className="btn-secondary text-sm !py-1 !px-2.5" data-testid={`provider-care-schedule-serviced-${s.id}`}>Serviced today</button>
                    <button type="button" onClick={() => remove(s.id)} className="text-sm text-equine-inkMuted underline" data-testid={`provider-care-schedule-remove-${s.id}`}>Remove</button>
                  </div>
                </div>
              ))}
            </div>
          </ReadRows>
          )}
        </>
      )}
    </Card>
  );
};

const ProviderMessagesCard = ({ state, horses }) => {
  const granted = state === "granted";
  const rows=useProviderRows(granted,"/service-provider/messages",value=>value?.items||[]);const {items,load,scope}=rows;
  const [horseId, setHorseId] = useState("");
  const [recipients, setRecipients] = useState([]);
  // FF-01-R006: "idle" (no horse chosen), "loading", "answered", or why the read didn't answer ("failed"/"refused").
  // FF-01-R006 (R006-1c-2), the lead (27 Nov 2026): on a 401 "The recipients are cleared, the line under the picker
  // becomes the sign-in line with its link, and the placeholder says the same words". So a 401 is "signedOut" here: no
  // recipient is selectable, there is no Try again, and Send waits as it does for any read that has not answered.
  const [recipientRead, setRecipientRead] = useState("idle");
  const [recipientAttempt, setRecipientAttempt] = useState(0);
  const [toUserId, setToUserId] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  // FF-27 D5: the directory listing a Share link attached (?share=). It goes only on this keyed send, only while
  // attached, and never into the saved draft; the server refuses a share on a send without a request id.
  const [shared, setShared] = useState(null);
  const [clearShare, setClearShare] = useState(0);
  const horseField = useRef(null);
  const attach = useCallback(found => { setShared(found); setTimeout(() => horseField.current?.focus(), 0); }, []);
  const editor=useWorkspaceEditor({adapter:"provider_message_editor",subjectId:"provider-dashboard",enabled:granted,form:{horse_id:horseId,to_user_id:toUserId,subject,body},setForm:value=>{setHorseId(value.horse_id||"");setToUserId(value.to_user_id||"");setSubject(value.subject||"");setBody(value.body||"");},emptyForm:{horse_id:"",to_user_id:"",subject:"",body:""},label:"Provider message",onSuccess:()=>{setShared(null);setClearShare(n=>n+1);toast.success("Message saved in the EquineSync inbox.");load();}});
  const busy=editor.busy;
  const {capture,requestConfig}=scope;
  useEffect(()=>{if(!granted||!horseId){setRecipients([]);setRecipientRead("idle");return;}let live=true;const current=capture();setRecipients([]);setRecipientRead("loading");
    api.get("/service-provider/messages/recipients",{...requestConfig,params:{horse_id:horseId}}).then(({data})=>{if(live&&current()){const list=data?.recipients||[];setRecipients(list);setRecipientRead("answered");setToUserId(previous=>list.some(p=>p.user_id===previous)?previous:"");}}).catch(err=>{if(live&&current()){setRecipients([]);setRecipientRead(readFailure(err));}});
    // On a failure the chosen recipient stays: Send waits for an answer that lists them. A late answer for the
    // previous horse is dropped by this cleanup.
    return()=>{live=false;};
  },[granted,horseId,capture,requestConfig,recipientAttempt]);
  const recipientWords={idle:"Choose a horse first",loading:"Loading recipients…",failed:"Recipients could not be loaded",refused:"Recipients aren't available to you",signedOut:"Sign in again to see this."}[recipientRead]
    ||(recipients.length?"Choose recipient":"Nobody can receive messages about this horse");
  const send=async event=>{event.preventDefault();await editor.execute("send",{horse_id:horseId,to_user_id:toUserId,subject:subject.trim(),body:body.trim(),
    ...(shared?{shared_listing_id:shared.listing_id}:{})});};

  return (
    <Card hover={false} className="mb-10" data-testid="provider-messages" data-messaging-state={state}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Messages</h2>
        </div>
        <StatusPill tone={granted ? "success" : "neutral"} testid="provider-messages-pill">
          {granted ? "Included in the Provider plan" : labelFor(state)}
        </StatusPill>
      </div>
      {!granted && (
        <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 text-sm text-equine-inkMuted" data-testid="provider-messages-locked">
          {MESSAGING_COPY[state] || MESSAGING_COPY.locked}
          {showsPlanLink(state) && <ProviderPlanLink testid="provider-messages-plan-link" lead={MESSAGING_COPY.upgrade} />}
        </div>
      )}
      {granted && (
        <>
          <OperationalRecoveryStatus editor={editor}/>{/* a pending action's receipt check stays, even when the list is refused */}
          <ShareFromLink onShare={attach} clear={clearShare} />
          {rows.failed !== "refused" && <>{/* the server refuses the send as it refused the list */}
          <p className="text-sm text-equine-inkMuted mb-3">Write about a horse you hold a grant for, to its owner, trainer or the barn's admin and managers. Messages are delivered in EquineSync; email or text delivery is enabled by EquineSync separately.</p>
          {editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={send} className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4" data-testid="provider-message-form">
            <select ref={horseField} value={horseId} onChange={(e) => setHorseId(e.target.value)} className="input-luxe" data-testid="provider-message-horse">
              <option value="">Horse</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <select value={toUserId} onChange={(e) => setToUserId(e.target.value)} className="input-luxe" data-testid="provider-message-to" disabled={!recipients.length}>
              <option value="">{recipientWords}</option>{recipients.map((p) => <option key={p.user_id} value={p.user_id}>{p.name} · {labelFor(p.relation)}</option>)}
            </select>
            {(recipientRead==="failed"||recipientRead==="refused")&&<div className="md:col-span-2"><ReadProblem kind={recipientRead} what="Recipients" testid="provider-message-recipients" onRetry={()=>setRecipientAttempt(n=>n+1)} /></div>}
            {recipientRead==="signedOut"&&<div className="md:col-span-2"><SignInAgain testid="provider-message-recipients" /></div>}
            <input value={subject} onChange={(e) => setSubject(e.target.value)} placeholder="Subject" className="input-luxe md:col-span-2" data-testid="provider-message-subject" />
            <textarea value={body} onChange={(e) => setBody(e.target.value)} placeholder="Message" rows={3} className="input-luxe md:col-span-2" data-testid="provider-message-body" />
            {shared && <div className="md:col-span-2"><SharedListingDraft shared={shared} disabled={editor.disabled} testid="provider-message-shared-listing"
              onRemove={() => { setShared(null); setClearShare(n => n + 1); }} /></div>}
            <div><button type="submit" disabled={editor.disabled||recipientRead!=="answered"||!recipients.some(p=>p.user_id===toUserId)} className="btn-primary text-sm disabled:opacity-50" data-testid="provider-message-send">{busy ? "Sending" : "Send"}</button></div>
          </form></fieldset></>}
          {rows.failed === "signedOut" ? <SignInAgain testid="provider-messages-list" /> : (
          <ReadRows answered={rows.answered} failed={rows.failed} pending={rows.pending} what="Messages" testid="provider-messages-list" onRetry={load} isEmpty={items.length === 0}
            empty={<div className="text-sm text-equine-inkMuted italic" data-testid="provider-messages-empty">No messages yet.</div>}>
            <ul className="space-y-2" data-testid="provider-messages-list">
              {items.map((m) => (
                <li key={m.id} data-testid={`provider-message-${m.id}`} className="rounded border border-equine-hairline px-3 py-2 text-sm">
                  <div className="flex items-center justify-between gap-3"><span className="text-equine-ink font-medium">{m.subject}</span><span className="text-sm text-equine-inkMuted">{fmtDate(m.created_at)}</span></div>
                  <div className="text-sm text-equine-inkMuted">{m.from_name || "You"}{m.horse_name ? ` · ${m.horse_name}` : ""}</div>
                  <div className="mt-1 text-equine-inkMuted whitespace-pre-wrap">{m.body}</div>
                  <SharedListingCard value={m.shared_listing} testid={`provider-message-shared-listing-${m.id}`} />
                </li>
              ))}
            </ul>
          </ReadRows>
          )}
        </>
      )}
    </Card>
  );
};

// G1 A9 (D-V11): certificates a provider files on the owner's behalf into the
// horse's own documents. Not a Provider plan capability; grant-scoped by the API.
const HorseCertificatesCard = ({ horses }) => {
  const recovery=useInputRecovery();
  const [chosen, setHorseId] = useState(horses[0]?.id || "");
  // FF-01-R006: a horse that drops out of the shared list (its grant ended) is never shown: the first one left is.
  const horseId = horses.some((h) => h.id === chosen) ? chosen : (horses[0]?.id || "");
  useEffect(() => { if (horseId !== chosen) setHorseId(horseId); }, [horseId, chosen]);
  if (horses.length === 0) return null;
  return (
    <Card hover={false} className="mb-10" data-testid="provider-horse-certificates">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Horse Certificates</h2>
        </div>
        <select value={horseId} onChange={e=>{const next=e.target.value;const change=()=>setHorseId(next);if(recovery)recovery.requestLeave(change).catch(()=>{});else change();}} className="input-luxe" data-testid="provider-horse-certificates-horse">
          {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
        </select>
      </div>
      <p className="text-sm text-equine-inkMuted mb-3">Coggins/EIA results, CVIs and vaccination certificates you file here go into the horse's own documents, owned by the horse owner. Included with every plan.</p>
      {horseId && <HorseDocumentsSection horseId={horseId} testid="provider-horse-documents" title="Documents on file" />}
    </Card>
  );
};

const ProviderDocumentsCard = ({ state, horses }) => {
  const granted = state === "granted";
  const rows=useProviderRows(granted,"/service-provider/documents",value=>value?.items||[]);const {items,load,scope}=rows;
  const kinds=Object.keys(DOCUMENT_KIND_LABEL);
  const [horseId, setHorseId] = useState("");
  const [kind, setKind] = useState("vet_report");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState(null);
  const [archiving, setArchiving] = useState(null);   // the document whose archiving is being confirmed
  const [archivingBusy, setArchivingBusy] = useState(false);
  const documentsRef = useRef(null);                  // where focus goes once an archived row is gone
  // A question about a document that is no longer listed (the context changed, or it went elsewhere) closes.
  useEffect(() => { if (archiving && !items.some((row) => row.id === archiving.id)) setArchiving(null); }, [items, archiving]);
  const files=usePrivateAttachments({adapter:"provider_document_editor",subjectId:"provider-dashboard",sourceVersion:"everyday-editor:v1",enabled:granted});
  const editor=useWorkspaceEditor({adapter:"provider_document_editor",subjectId:"provider-dashboard",enabled:granted,form:{horse_id:horseId,kind,title},setForm:value=>{setHorseId(value.horse_id||"");setKind(value.kind||"vet_report");setTitle(value.title||"");},emptyForm:{horse_id:"",kind:"vet_report",title:""},label:"Provider document",onSuccess:()=>{setFile(null);files.clearDisplay();toast.success("Document attached.");load();}});
  const busy=editor.busy;
  const upload=async event=>{event.preventDefault();const selected=file||files.files[0];if(!selected||!horseId)return;const current=scope.capture();try{await files.sync();if(current())await editor.execute("attach",{horse_id:horseId,kind,title,private_draft_id:files.draftId,private_attachment_id:selected.attachment_id});}catch(error){if(current())toast.error(error.message);}};
  const open=async doc=>{const current=scope.capture();try{await openProtectedFile(`/service-provider/documents/${doc.id}/download`,doc.filename,{requestConfig:scope.requestConfig,current});}catch{if(current())toast.error("Could not open the document.");}};

  const archive = async (doc) => {
    const current=scope.capture();
    setArchivingBusy(true);
    try {
      await api.delete(`/service-provider/documents/${doc.id}`,scope.requestConfig);
      if(!current())return;
      setArchiving(null);
      documentsRef.current?.focus();
      toast.success(removedToast("Archive"));
      load();
    } catch (err) {
      const words = await refusalWords(err, DOCUMENTS_COPY, "Could not archive the document.");
      if(current())toast.error(words);
    } finally {
      setArchivingBusy(false);
    }
  };

  return (
    <Card hover={false} className="mb-10" data-testid="provider-documents" data-documents-state={state}>
      <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Provider Documents</h2>
        </div>
        <StatusPill tone={granted ? "success" : "neutral"} testid="provider-documents-pill">
          {granted ? "Included in the Provider plan" : labelFor(state)}
        </StatusPill>
      </div>
      {!granted && (
        <div
          className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 px-5 py-4 text-sm text-equine-inkMuted"
          data-testid="provider-documents-locked"
        >
          {DOCUMENTS_COPY[state] || DOCUMENTS_COPY.locked}
          {showsPlanLink(state) && <ProviderPlanLink testid="provider-documents-plan-link" lead={DOCUMENTS_COPY.upgrade} />}
        </div>
      )}
      {granted && (
        <>
          <OperationalRecoveryStatus editor={editor}/>{/* a pending action's receipt check stays, even when the list is refused */}
          {rows.failed !== "refused" && <>{/* the server refuses the upload as it refused the list */}
          {(editor.sourceError||files.error)&&<p role="alert">{editor.sourceError||files.error}</p>}<fieldset disabled={editor.disabled}><form onSubmit={upload} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4" data-testid="provider-document-form">
            <select value={horseId} onChange={(e) => setHorseId(e.target.value)} className="input-luxe" data-testid="provider-document-horse">
              <option value="">Horse</option>
              {horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <select value={kind} onChange={(e) => setKind(e.target.value)} className="input-luxe" data-testid="provider-document-kind">
              {(kinds.length ? kinds : Object.keys(DOCUMENT_KIND_LABEL)).map((k) => <option key={k} value={k}>{DOCUMENT_KIND_LABEL[k] || labelFor(k)}</option>)}
            </select>
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title (optional)" className="input-luxe" data-testid="provider-document-title" />
            <div className="flex items-center gap-2">
              <input type="file" accept={DOCUMENT_UPLOAD.accept} aria-label={`Document file (${documentUploadHint})`} aria-describedby="provider-document-file-hint" disabled={!files.ready||files.busy} onChange={async event=>{const chosen=event.target.files?.[0];event.target.value="";const problem=documentFileProblem(chosen);if(problem){toast.error(problem);return;}if(chosen){const current=scope.capture();try{const saved=await files.preserve(chosen);if(current())setFile(saved);}catch(error){if(current())toast.error(error.message);}}}} className="text-sm" data-testid="provider-document-file" />
              <button type="submit" disabled={editor.disabled || files.busy || !files.ready} className="btn-primary text-sm disabled:opacity-50" data-testid="provider-document-upload">
                {busy ? "Uploading" : "Upload"}
              </button>
            </div>
            <p id="provider-document-file-hint" className="md:col-span-4 text-sm text-equine-inkMuted" data-testid="provider-document-file-hint">{documentUploadHint}</p>
          </form></fieldset>{files.files.map(retained=><div key={retained.attachment_id} className="text-sm">{retained.name} · {retained.state}<button type="button" className="underline ml-2" disabled={editor.disabled} onClick={()=>setFile(retained)}>Use this file</button><button type="button" className="underline ml-2" disabled={editor.disabled||files.busy} onClick={async()=>{const current=scope.capture();try{await files.remove(retained.attachment_id);if(current()&&file?.attachment_id===retained.attachment_id)setFile(null);}catch(error){if(current())toast.error(error.message);}}}>Discard private file</button></div>)}</>}
          <div ref={documentsRef} tabIndex={-1} role="group" aria-label="Your documents" data-testid="provider-document-card-list">
          {rows.failed === "signedOut" ? <SignInAgain testid="provider-documents-list" /> : (
          <ReadRows answered={rows.answered} failed={rows.failed} pending={rows.pending} what="Provider documents" testid="provider-documents-list" onRetry={load} isEmpty={items.length === 0}
            empty={<div className="text-sm text-equine-inkMuted">No documents yet. {documentUploadHint}, on the horses you hold grants for.</div>}>
            <div className="space-y-2">
              {items.map((doc) => (
                <div key={doc.id} className="flex items-center justify-between gap-3 rounded-lg border border-equine-hairline bg-equine-soft/55 px-4 py-3" data-testid={`provider-document-${doc.id}`}>
                  <div className="min-w-0">
                    <div className="text-equine-ink text-[15px] truncate">{doc.title || doc.filename}</div>
                    <div className="text-sm text-equine-inkMuted">{doc.horse_name} · {DOCUMENT_KIND_LABEL[doc.kind] || labelFor(doc.kind)} · {doc.uploaded_at ? `received ${fmtDate(doc.uploaded_at)}` : `started ${fmtDate(doc.created_at)}`} · {labelFor(doc.status)}</div>
                    {storedFileFacts(doc) && <div className="text-sm text-equine-inkMuted truncate" data-testid={`provider-document-stored-${doc.id}`}>{storedFileFacts(doc)}</div>}
                  </div>
                  <div className="flex items-center gap-2">
                    {doc.status === "uploaded" && <button type="button" onClick={() => open(doc)} aria-label={`Open ${doc.title || doc.filename}`} className="btn-secondary text-sm">Open</button>}
                    <button type="button" onClick={() => setArchiving(doc)} aria-label={`Archive ${doc.title || doc.filename}`} className="btn-secondary text-sm" data-testid={`provider-document-archive-${doc.id}`}>Archive</button>
                  </div>
                </div>
              ))}
              {archiving && (
                <DocumentRemovalConfirm key={archiving.id} testid="provider-document-archive-confirm" name={archiving.title || archiving.filename} verb="Archive"
                  busy={archivingBusy} onConfirm={() => archive(archiving)} onCancel={() => setArchiving(null)} />
              )}
            </div>
          </ReadRows>
          )}
          </div>
        </>
      )}
    </Card>
  );
};

const RefreshButton = ({ onClick, refreshing }) => (
  <button onClick={onClick} disabled={refreshing} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" data-testid="provider-dashboard-refresh">
    <RefreshCw className="w-4 h-4" /> Refresh
  </button>
);

const Panel = ({ title, icon: Icon, rows, empty, render, wide = false }) => (
  <Card hover={false} data-testid={`provider-${title.toLowerCase().replace(/[^a-z]+/g, "-")}`} className={wide ? "mb-10" : ""}>
    <div className="flex items-center gap-2 mb-4">
      <Icon className="w-4 h-4 text-equine-lilac" />
      <h2 className="font-display text-2xl text-equine-ink">{title}</h2>
    </div>
    {rows.length === 0 ? (
      <div className="rounded-lg border border-dashed border-equine-hairline bg-equine-soft/45 py-8 px-5 text-center">
        <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-equine-ice" />
        <div className="text-sm leading-relaxed text-equine-inkMuted">{empty}</div>
      </div>
    ) : (
      <div className={wide ? "grid grid-cols-1 lg:grid-cols-2 gap-3" : "space-y-3"}>
        {rows.map((row) => (
          <div key={row.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4">{render(row)}</div>
        ))}
      </div>
    )}
  </Card>
);
