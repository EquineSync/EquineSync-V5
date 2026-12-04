import React, { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import useNotificationSettings from "../hooks/useNotificationSettings";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api } from "../lib/api";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { Card } from "./Primitives";

const defaults = { paperwork_renewal_days: "" };
const fromServer = (data) => data?.paperwork_renewal_stored === false ? defaults : data;

export default function PaperworkRenewalCard(props) {
  const { user } = useAuth();
  return <PaperworkRenewalEntry key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role])} {...props} />;
}

function PaperworkRenewalEntry({ className }) {
  const { state, hash } = useLocation();
  const { user, barnId, capture, locked, requestConfig } = useOperationalContext();
  const [offer, setOffer] = useState({ status: "loading" });
  const sequence = useRef(0);
  const readOffer = useCallback(async () => {
    const attempt = ++sequence.current;
    const current = capture();
    const isCurrent = () => current() && attempt === sequence.current;
    if (!isCurrent() || !requestConfig._expectedUser || !barnId) return;
    setOffer({ status: "loading", attempt });
    try {
      const { data } = await api.get("/editor-sources/paperwork_renewal", {
        ...requestConfig, params: { subject_id: barnId },
      });
      if (isCurrent()) setOffer({ status: data?.source_version ? "enabled" : "error", attempt });
    } catch (error) {
      const status = error?.response?.status;
      if (isCurrent()) setOffer({ status: status === 404 ? "paused" : status === 403 ? "denied" : "error", attempt });
    }
  }, [barnId, capture, requestConfig]);
  useEffect(() => { readOffer(); }, [readOffer]);

  const draft = state?.paperworkDraft;
  const draftId = hash === "#paperwork-renewal" && draft?.actor === user?.id && draft?.barn === barnId
    ? draft.id : undefined;
  if (locked) return null;
  if (offer.status === "error") return (
    <Card className={className}>
      <h3 className="font-display text-2xl text-equine-ivory">Paperwork renewal</h3>
      <p role="alert">Paperwork renewal settings could not be checked.</p>
      <button type="button" className="btn-secondary" onClick={readOffer}>Retry paperwork source</button>
    </Card>
  );
  if (offer.status !== "enabled" && !(offer.status === "paused" && draftId)) return null;
  // When paused, the catalogue explicitly selects an existing draft. Opening
  // by ID reauthorizes that draft and cannot create a replacement.
  return <PaperworkRenewalEditor key={JSON.stringify([offer.attempt, draftId])} className={className}
    canEdit={offer.status === "enabled"} draftId={draftId} retryRecovery={readOffer} />;
}

function PaperworkRenewalEditor({ className, canEdit, draftId, retryRecovery }) {
  const { hash } = useLocation();
  const [offered, setOffered] = useState(null);
  const { form, setForm, loaded, loadError, editor, reload } = useNotificationSettings({
    adapter: "paperwork_renewal",
    url: "/barn",
    label: "Paperwork renewal",
    defaults,
    fromServer,
    onRead: data => setOffered(canEdit && data?.paperwork_renewal_enabled === true),
    loadAfterSource: true,
    recoveryDraftId: draftId,
  });
  const unavailable = !canEdit || offered === false || editor.sourceStatus === 404 || editor.sourceStatus === 403;
  useEffect(() => {
    if (offered && !unavailable && hash === "#paperwork-renewal") {
      document.getElementById("paperwork-renewal")?.scrollIntoView?.();
    }
  }, [hash, offered, unavailable]);
  const recoveryRetry = (editor.recovery.openFailed || editor.recovery.status === "unavailable") && !editor.pending && !editor.locked;
  const retry = recoveryRetry && (
    <button type="button" className="btn-secondary" onClick={retryRecovery}>Retry private recovery</button>
  );
  if (unavailable) return editor.pending || draftId ? <><OperationalRecoveryStatus editor={editor} />{retry}</> : null;
  const days = Number(form.paperwork_renewal_days);
  const valid = Number.isSafeInteger(days) && days > 0;
  const reviewing = editor.pending ? null : editor.sourceReview;
  const reviewedDays = reviewing?.review[0]?.values?.paperwork_renewal_days;
  const disabled = !offered || !loaded || !editor.recovery.ready || editor.disabled || Boolean(editor.error || loadError || reviewing);
  const save = async (event) => {
    event.preventDefault();
    if (!offered || !valid || disabled) return;
    if (await editor.execute("save", { paperwork_renewal_days: days })) {
      toast.success("Paperwork renewal saved");
    }
  };

  return (
    <Card className={className} id="paperwork-renewal">
      <h3 className="font-display text-2xl text-equine-ivory">Paperwork renewal</h3>
      <p className="mt-2 max-w-xl text-sm text-equine-inkMuted" id="paperwork-renewal-description">
        This interval applies to waivers and registered acknowledgments in paperwork review.
        Until you save a barn interval, paperwork review uses renewal periods from current templates, with a default of 365 days.
        When several templates share the current version, review uses the longest recorded period.
        Save 365 days to set yearly renewal for the barn.
      </p>
      <OperationalRecoveryStatus editor={editor} />
      {retry}
      {loadError && (
        <div>
          <p role="alert">{loadError}</p>
          <button type="button" className="btn-secondary" disabled={editor.locked} onClick={reload}>Reload paperwork renewal</button>
        </div>
      )}
      {editor.sourceError && <p role="alert">{editor.sourceError}</p>}
      {!editor.pending && !reviewing && (editor.sourceError || editor.error) && (
        <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.reviewSource}>
          Review current renewal interval
        </button>
      )}
      {reviewing && (
        <div className="mt-2">
          <p>{reviewedDays == null ? "This barn uses template renewal periods." : `The barn's saved interval is ${reviewedDays} days.`}</p>
          <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.acceptReviewedSource}>
            Continue with my entry
          </button>
        </div>
      )}
      {loaded && offered && (
        <form onSubmit={save} className="mt-4">
          <fieldset disabled={disabled} className="flex flex-wrap items-end gap-3">
            <label className="block">
              <span className="block text-sm mb-1.5">Paperwork renewal days</span>
              <input
                type="number"
                min={1}
                max={Number.MAX_SAFE_INTEGER}
                step={1}
                required
                placeholder="Set a number of days"
                aria-describedby="paperwork-renewal-description"
                value={form.paperwork_renewal_days}
                onChange={event => setForm({ paperwork_renewal_days: event.target.value })}
                className="w-full rounded-lg border border-equine-graphite/60 bg-equine-soft px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none"
              />
            </label>
            <button type="submit" disabled={!valid || disabled} className="btn-primary disabled:opacity-50">
              {editor.busy ? "Saving…" : "Save paperwork renewal"}
            </button>
          </fieldset>
        </form>
      )}
    </Card>
  );
}
