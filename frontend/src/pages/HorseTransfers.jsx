import React, { useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import TransferContinuity, { errorText, useAttemptId } from "../components/TransferContinuity";
import { Link, useSearchParams } from "react-router-dom";
import BackLink from "../components/BackLink";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import UnavailableState from "../components/UnavailableState";

const boundedOwnershipId = value => typeof value === "string" && value.length <= 256 && value.trim().length > 0;
// Care Command IDs use only this alphabet and 6..128 characters. Do not
// normalize an invalid original ID into a different operation identity.
const ownershipRequestId = value => typeof value === "string" && value.length >= 6
  && value.length <= 128 && !/[^A-Za-z0-9_-]/.test(value);
const ownershipSourceVersion = value => typeof value === "string" && value.length <= 128 && value.trim().length > 0;
const ownershipObject = (value, required, optional = []) => {
  if (!value || typeof value !== "object" || Array.isArray(value)
    || ![Object.prototype, null].includes(Object.getPrototypeOf(value))) return false;
  const keys = Reflect.ownKeys(value);
  return required.every(key => keys.includes(key)) && keys.every(key =>
    [...required, ...optional].includes(key) && Object.getOwnPropertyDescriptor(value, key).enumerable
      && Object.prototype.hasOwnProperty.call(Object.getOwnPropertyDescriptor(value, key), "value"));
};

// Care P0 transport only: this private, ephemeral snapshot grants no authority
// and is NOT an additional recovery payload field. The shared owner preserves
// scope in pendingCreate.original_scope with the first attempt; existing form,
// context and base retain their existing storage. Never rebase a restored O.
export function freezeOwnershipCompletionOperation(original) {
  const invalid = () => { throw new Error("The original ownership operation is unavailable. Keep the existing attempt held."); };
  if (!ownershipObject(original, ["action", "request_id", "original_scope", "context", "base_version", "data"])) return invalid();
  const { action, request_id, original_scope: scope, context, base_version, data } = original;
  if (!["accept", "complete"].includes(action) || !ownershipRequestId(request_id)
    || !ownershipObject(scope, ["actor_id", "barn_id"]) || !boundedOwnershipId(scope.actor_id) || !boundedOwnershipId(scope.barn_id)
    || !ownershipObject(context, ["subject_id", "record_id", "source_version"])
    || ![context.subject_id, context.record_id].every(boundedOwnershipId) || !ownershipSourceVersion(context.source_version)
    || typeof base_version !== "string" || base_version.length !== 64 || !/^[0-9a-f]{64}$/.test(base_version)) return invalid();
  if (action === "accept") {
    if (context.record_id === "new" || !ownershipObject(data, [], ["reason"])) return invalid();
  } else if (context.record_id !== "new" || !ownershipObject(data, ["to_owner_id", "reason"], ["effective_date"])
    || !boundedOwnershipId(data.to_owner_id)) return invalid();
  if ((Object.prototype.hasOwnProperty.call(data, "reason") && (typeof data.reason !== "string" || data.reason.length > 2000))
    || (Object.prototype.hasOwnProperty.call(data, "effective_date") && data.effective_date !== null
      && (typeof data.effective_date !== "string" || data.effective_date.length > 128))) return invalid();
  return Object.freeze({
    action, request_id, base_version,
    original_scope: Object.freeze({ actor_id: scope.actor_id, barn_id: scope.barn_id }),
    context: Object.freeze({ subject_id: context.subject_id, record_id: context.record_id, source_version: context.source_version }),
    data: Object.freeze({ ...data }),
  });
}

const ownershipCommandUrl = action => `${action === "accept" ? "/horse-transfers" : ""}/editor-commands/horse_ownership_completion/${action}`;
const ownershipReceiptRequest = (action, requestId, scope) => Object.freeze({
  url: `${ownershipCommandUrl(action)}/${encodeURIComponent(requestId)}`,
  config: Object.freeze({ params: Object.freeze({ original_actor_id: scope.actor_id, original_barn_id: scope.barn_id }) }),
});

// The coordinated four-field pending marker is the only restored selector
// source. Old three-field markers remain stored/held; no current-scope fallback.
export function ownershipCompletionReceiptRequest(pending) {
  if (!ownershipObject(pending, ["request_id", "action", "state", "original_scope"])
    || !["accept", "complete"].includes(pending.action) || pending.state !== "unknown"
    || !ownershipRequestId(pending.request_id)
    || !ownershipObject(pending.original_scope, ["actor_id", "barn_id"])
    || !boundedOwnershipId(pending.original_scope.actor_id) || !boundedOwnershipId(pending.original_scope.barn_id)) {
    throw new Error("The original acceptance selectors are unavailable. Keep the existing attempt held.");
  }
  return ownershipReceiptRequest(pending.action, pending.request_id, pending.original_scope);
}

// Describes both actual P0 routes without executing either. No current actor or
// barn parameter exists: a retry/check cannot silently change original scope.
export function ownershipCompletionTransport(original) {
  const operation = freezeOwnershipCompletionOperation(original);
  const url = ownershipCommandUrl(operation.action);
  return Object.freeze({
    operation,
    post: Object.freeze({ url, body: Object.freeze({
      request_id: operation.request_id, original_scope: operation.original_scope,
      context: operation.context, base_version: operation.base_version, data: operation.data,
    }) }),
    get: ownershipReceiptRequest(operation.action, operation.request_id, operation.original_scope),
  });
}

// This is a receipt shape check, not authority or proof verification. The real
// source/receipt contracts and shared registrations must precede integration.
export function hasCommittedOwnershipEffect(result) {
  const keys = ["effect", "effect_state", "operation_id", "proof_id"];
  const boundedId = value => typeof value === "string" && value.length <= 256 && value.trim().length > 0;
  return Boolean(result && typeof result === "object" && !Array.isArray(result)
    && Reflect.ownKeys(result).length === keys.length
    && keys.every(key => Object.prototype.hasOwnProperty.call(result, key))
    && result.effect === "ownership" && result.effect_state === "committed"
    && boundedId(result.operation_id) && boundedId(result.proof_id));
}

// P0 returns the closed response, without legacy request/adapter/action echoes.
// This projection cannot replace the owning hook's original-operation binding.
export function ownershipCompletionResult(response) {
  if (!ownershipObject(response, ["state", "result"]) || response.state !== "completed"
    || !hasCommittedOwnershipEffect(response.result)) return null;
  const { effect, effect_state, operation_id, proof_id } = response.result;
  return { effect, effect_state, operation_id, proof_id };
}

// Independently testable controls for an existing registered editor. An unknown
// outcome stays attached to that editor's original pending attempt; these
// controls neither construct a request identity nor discard/replay an attempt.
export function HorseOwnershipCompletionControls({ editor, onCompleted }) {
  const [held, setHeld] = useState(false);
  const [working, setWorking] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [contextHeld, setContextHeld] = useState(false);
  const [message, setMessage] = useState("");
  const gate = useRef(false);
  const finished = useRef(false);
  const live = useRef(true);
  const latest = useRef(editor);
  latest.current = editor;
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);

  const checking = Boolean(editor.pending || editor.pendingAttempt || held);
  const locked = Boolean(editor.locked || contextHeld);
  const unavailable = locked || completed || working || editor.busy
    || typeof editor.capture !== "function"
    || (checking ? typeof editor.check !== "function" : editor.disabled || typeof editor.execute !== "function");

  const act = async () => {
    if (gate.current || finished.current || unavailable) return;
    const current = editor.capture();
    if (typeof current !== "function" || !current()) return;
    gate.current = true;
    setWorking(true);
    setMessage("");
    try {
      const response = checking ? await editor.check() : await editor.execute("accept", {});
      if (!live.current || !current() || latest.current.locked) return;
      if (response == null && !checking) {
        // The hook consumes proven preclaim rejection and returns null, but it
        // also returns null for unknown outcomes. Its pending/pendingAttempt
        // state decides whether the original attempt still needs checking;
        // null alone is neither a no-effect proof nor a new independent hold.
        return;
      }
      if (!hasCommittedOwnershipEffect(response?.data)) {
        setHeld(true);
        setMessage("Ownership acceptance is not confirmed. Check the original acceptance; do not submit another.");
        return;
      }
      const result = {
        effect: response.data.effect, effect_state: response.data.effect_state,
        operation_id: response.data.operation_id, proof_id: response.data.proof_id,
      };
      finished.current = true;
      setCompleted(true);
      setHeld(false);
      try { await onCompleted?.(result); }
      catch {
        if (live.current && current() && !latest.current.locked) {
          setMessage("Ownership completion was recorded. Refresh the record; do not submit it again.");
        }
      }
    } catch (failure) {
      if (live.current && current() && !latest.current.locked) {
        const preclaimRejection = !checking && !latest.current.pending && !latest.current.pendingAttempt
          && failure?.response?.data?.detail?.code === "editor_command_rejected";
        if (preclaimRejection) {
          setMessage("Acceptance was not recorded. Review the request before trying again.");
        } else {
          setHeld(true);
          setMessage("Ownership acceptance is not confirmed. Check the original acceptance; do not submit another.");
        }
      }
    } finally {
      gate.current = false;
      if (live.current) {
        setWorking(false);
        if (!current()) setContextHeld(true);
      }
    }
  };

  return (
    <div aria-label="Ownership completion">
      <button type="button" onClick={act} disabled={Boolean(unavailable)}
        className="min-h-11 px-4 py-2 rounded border border-equine-inkMuted/30 disabled:opacity-40">
        {completed ? "Ownership Completion Recorded" : checking ? "Check Original Acceptance" : "Accept Ownership"}
      </button>
      <p role="status" aria-live="polite">
        {locked ? "This acceptance is held in its original context. Reopen it there to check the original outcome."
          : message || (checking ? "Keep the original acceptance held until its outcome is confirmed." : "")}
      </p>
      {!locked && editor.error ? <p role="alert">{editor.error}</p> : null}
      {!locked && editor.auditNotice?.message ? <p role="status">{editor.auditNotice.message}</p> : null}
    </div>
  );
}

const EMPTY_OWNERSHIP_COMPLETION_FORM = {};

function DormantOwnershipCompletion({ horseId, transferId }) {
  const [form, setForm] = useState(EMPTY_OWNERSHIP_COMPLETION_FORM);
  const editor = useRegisteredEditor({
    adapter: "horse_ownership_completion", subjectId: horseId, recordId: transferId,
    routePrefix: "/horse-transfers", form, setForm, emptyForm: EMPTY_OWNERSHIP_COMPLETION_FORM,
    sourceVersion: null, baseVersion: null, enabled: false, label: "Ownership acceptance",
    retainOriginalScope: true, validateDomainResult: hasCommittedOwnershipEffect,
  });
  // P1/P2 activation is withheld. These documented Care options request original
  // scope retention and the closed HLC result boundary; Care's shared hook owns
  // captured-attempt binding. Its implementation is not yet composed here, and
  // approved source/base binding remains unavailable. Options and transport
  // helpers do not replace that lifecycle or turn a source view into authority.
  return (
    <fieldset disabled aria-label="Ownership acceptance unavailable">
      <p>Ownership acceptance is unavailable until its source and recovery contracts are connected.</p>
      <HorseOwnershipCompletionControls editor={editor} />
    </fieldset>
  );
}

// Exported for later reviewed integration only. TransferCard deliberately keeps
// its shipped wiring below; no runtime path mounts this dormant keyed wrapper.
// There is intentionally no caller-controlled ready/enabled/sourceView prop.
export function HorseOwnershipCompletion({ horseId, transferId }) {
  return <DormantOwnershipCompletion key={JSON.stringify([horseId, transferId])}
    horseId={horseId} transferId={transferId} />;
}

const STATUS_COPY = {
  owner_approved: "Owner approved",
  barn_approved: "Barn approved",
  pending_acceptance: "Pending acceptance",
  accepted: "Accepted",
  canceled: "Canceled",
};

// What staged acceptance will and will not do, reviewed before accepting.
function AcceptReview({ review, onConfirm, onClose, working }) {
  const items = review.critical_items || [];
  return (
    <section data-testid="transfer-accept-review"
      className="mt-4 rounded border border-equine-inkMuted/20 bg-equine-inkMuted/5 p-3 space-y-2 text-sm text-equine-inkMuted">
      <p>Accepting makes you the owner now.</p>
      <p>
        {review.physical_movement_required
          ? "The horse stays at its current barn until a move to your barn is started and the receiving barn accepts it."
          : "The horse stays at its current barn."}
      </p>
      {items.length ? (
        <p>{items.length} critical care item{items.length === 1 ? "" : "s"} (medication, injury or stall rest) will need to be confirmed as handed over.</p>
      ) : null}
      <div className="flex gap-2">
        <button type="button" onClick={onConfirm} disabled={working} data-testid="transfer-accept-confirm"
          className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/30 bg-equine-inkMuted/10 hover:bg-equine-inkMuted/20 text-equine-ink px-4 py-2 rounded disabled:opacity-40">
          {working ? "Accepting…" : "Confirm Acceptance"}
        </button>
        <button type="button" onClick={onClose} disabled={working}
          className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 text-equine-inkMuted px-4 py-2 rounded">
          Not Now
        </button>
      </div>
    </section>
  );
}

function TransferCard({ transfer, onAccepted, canBarnApprove, staged, isRecipient, minor }) {
  const [preview, setPreview] = useState(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [review, setReview] = useState(null);
  const [acceptId, clearAcceptId] = useAttemptId(`transfer-accept-${transfer.id}`);

  const loadPreview = async () => {
    setLoadingPreview(true);
    setError(null);
    try {
      const response = await api.get(`/horse-transfers/${transfer.id}/export-preview`);
      setPreview(response.data);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not load transfer preview.");
    } finally {
      setLoadingPreview(false);
    }
  };

  const barnApprove = async () => {
    setWorking(true);
    setError(null);
    try {
      await api.post(`/horse-transfers/${transfer.id}/barn-approve`, {});
      onAccepted();
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not approve transfer.");
    } finally {
      setWorking(false);
    }
  };

  const accept = async () => {
    setWorking(true);
    setError(null);
    try {
      // Ask the server which acceptance runs here if the page has not heard yet.
      const isStaged = staged ?? Boolean((await api.get("/horse-transfers/capabilities")).data?.staged_continuity?.available);
      if (isStaged) {
        const response = await api.get(`/horse-transfers/${transfer.id}/continuity-preview`);
        setReview(response.data);
      } else {
        await api.post(`/horse-transfers/${transfer.id}/accept`, {});
        onAccepted();
      }
    } catch (e) {
      setError(errorText(e, "Could not accept transfer."));
    } finally {
      setWorking(false);
    }
  };

  const confirmAccept = async () => {
    setWorking(true);
    setError(null);
    try {
      await api.post(`/horse-transfers/${transfer.id}/accept`, {
        request_id: acceptId, review_version: review.review_version,
      });
      clearAcceptId();
      setReview(null);
      onAccepted();
    } catch (e) {
      if (e?.response?.data?.detail?.code === "transfer_review_changed") setReview(null);
      setError(errorText(e, "Acceptance is not confirmed. Check this transfer again before retrying."));
    } finally {
      setWorking(false);
    }
  };

  return (
    <article
      data-testid={`horse-transfer-card-${transfer.id}`}
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
    >
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3">
        <div className="min-w-0">
          <div className="label-eyebrow">Horse Passport</div>
          <div className="text-[18px] font-serif text-equine-inkMuted mt-1 break-words">
            {transfer.horse_name || transfer.horse_id}
          </div>
          <div className="text-sm text-equine-inkMuted mt-2">
            {[STATUS_COPY[transfer.status] || transfer.status, fmtDate(transfer.created_at)].filter(Boolean).join(" · ")}
          </div>
        </div>
        <div className="flex flex-col sm:flex-row gap-2">
          <button
            type="button"
            onClick={loadPreview}
            disabled={loadingPreview || working}
            data-testid={`horse-transfer-preview-${transfer.id}`}
            className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-inkMuted/10 px-4 py-2 rounded disabled:opacity-40"
          >
            {loadingPreview ? "Loading…" : "Preview"}
          </button>
          {transfer.status === "owner_approved" && canBarnApprove ? (
            <button
              type="button"
              onClick={barnApprove}
              disabled={working}
              data-testid={`horse-transfer-barn-approve-${transfer.id}`}
              className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-inkMuted/10 px-4 py-2 rounded disabled:opacity-40"
            >
              {working ? "Approving…" : "Barn Approve"}
            </button>
          ) : null}
          {transfer.status !== "accepted" && isRecipient ? (
            <button
              type="button"
              onClick={accept}
              disabled={working || transfer.status === "owner_approved"}
              data-testid={`horse-transfer-accept-${transfer.id}`}
              className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/30 bg-equine-inkMuted/10 hover:bg-equine-inkMuted/20 text-equine-ink px-4 py-2 rounded disabled:opacity-40"
            >
              {working ? "Accepting…" : "Accept"}
            </button>
          ) : null}
        </div>
      </div>
      {review ? (
        <AcceptReview review={review} working={working} onConfirm={confirmAccept} onClose={() => setReview(null)} />
      ) : null}
      {transfer.continuity ? <TransferContinuity transfer={transfer} onChanged={onAccepted} readOnly={minor} /> : null}
      {preview ? (
        <section
          data-testid={`horse-transfer-preview-body-${transfer.id}`}
          className="mt-4 rounded border border-equine-inkMuted/10 bg-equine-inkMuted/5 p-3"
        >
          <div className="text-sm text-equine-inkMuted">
            {(preview.categories || []).join(", ")}
          </div>
          <pre className="mt-3 max-h-52 overflow-auto whitespace-pre-wrap text-sm text-equine-inkMuted">
            {JSON.stringify(preview, null, 2)}
          </pre>
        </section>
      ) : null}
      {error ? (
        <div
          data-testid={`horse-transfer-error-${transfer.id}`}
          className="mt-3 text-sm text-equine-ink border border-equine-inkMuted/30 bg-equine-inkMuted/5 px-3 py-2 rounded"
        >
          {error}
        </div>
      ) : null}
    </article>
  );
}

export default function HorseTransfers() {
  const { user } = useAuth();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const canBarnApprove = ["admin", "barn_manager"].includes((user?.role || "").toLowerCase());
  const [staged, setStaged] = useState(null);
  // FF-07-R009: the horse's page links here for that horse only.
  const [params] = useSearchParams();
  const horseId = params.get("horse_id");

  const readEpoch = useRef(0);   // a reply for an earlier filter never overwrites the current one
  // G-181: the horse's own name, so the line names it with nothing pending. Kept with its id: another horse's never shows.
  const [namedHorse, setNamedHorse] = useState(null);
  const refetch = () => {
    const epoch = ++readEpoch.current;
    setLoading(true);
    setError(null);
    setItems([]);   // FF-07-R009: nothing of the last read (another horse's name, say) outlives it
    if (horseId) {
      // A refused or failed read shows nothing new: the line falls back to the transfer's name, then to "one horse".
      api.get(`/horses/${encodeURIComponent(horseId)}`)
        .then((response) => {
          if (epoch !== readEpoch.current) return;
          setNamedHorse(response.data?.name ? { id: horseId, name: response.data.name } : null);
        })
        .catch(() => { if (epoch === readEpoch.current) setNamedHorse(null); });
    }
    api.get("/horse-transfers/pending", horseId ? { params: { horse_id: horseId } } : undefined)
      .then((response) => {
        if (epoch !== readEpoch.current) return;
        setItems(response.data?.items || []);
        setLoading(false);
      })
      .catch((e) => {
        if (epoch !== readEpoch.current) return;
        // FF-07-R009: a refusal shows the safe unavailable state; a failure says so in words, never a raw reason.
        const detail = e?.response?.data?.detail;
        setError([401, 403, 404].includes(e?.response?.status) ? { refused: true }
          : { text: typeof detail === "string" && detail ? detail : detail?.message || "Transfers couldn't be loaded." });
        setLoading(false);
      });
  };

  useEffect(() => {
    api.get("/horse-transfers/capabilities")
      .then((response) => setStaged(Boolean(response.data?.staged_continuity?.available)))
      .catch(() => setStaged(null));
  }, []);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { refetch(); }, [horseId]);

  if (loading) {
    return <div className="p-6 text-equine-inkMuted" data-testid="horse-transfers-loading">Loading…</div>;
  }
  const heading = (
    <>
      <BackLink />
      <header className="space-y-2">
        <div className="label-eyebrow">Horse Passport</div>
        <h1 className="text-3xl sm:text-4xl font-serif text-equine-inkMuted"><FeatureHomeTitle>Pending Transfers</FeatureHomeTitle></h1>
        {horseId && (
          <p className="text-sm text-equine-inkMuted" data-testid="horse-transfers-filter">
            For {(namedHorse?.id === horseId && namedHorse.name) || items[0]?.horse_name || "one horse"} only. <Link to="/horse-transfers" className="underline">Show every transfer</Link>
          </p>
        )}
      </header>
    </>
  );
  if (error) {
    return (
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-transfers-page">
        {heading}
        {error.refused
          ? <UnavailableState testid="horse-transfers-unavailable" message="These transfers aren't available to you." />
          : <div className="space-y-3">
            <div className="text-equine-ink" role="alert" data-testid="horse-transfers-error">{error.text}</div>
            <button type="button" className="btn-secondary min-h-11" onClick={refetch} data-testid="horse-transfers-retry">Try Again</button>
          </div>}
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="horse-transfers-page">
      {heading}
      {items.length ? (
        <div className="grid gap-3">
          {items.map((transfer) => (
            <TransferCard
              key={transfer.id}
              transfer={transfer}
              onAccepted={refetch}
              canBarnApprove={canBarnApprove}
              staged={staged}
              isRecipient={(transfer.to_owner_user_id === user?.id || transfer.accepts_as_guardian) && !isMinorAccount(user)}
              minor={isMinorAccount(user)}
            />
          ))}
        </div>
      ) : (
        <section
          data-testid="horse-transfers-empty"
          className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-5 text-sm text-equine-inkMuted"
        >
          No pending horse passport transfers.
        </section>
      )}
    </div>
  );
}
