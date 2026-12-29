import React, { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, sessionIdentity, subscribeAuthorityChanges } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { useRequestIds } from "../lib/riderAssessments";
import { Cadence, goalLine, ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

const excludedWork = new Set(["not_completed", "already_published", "no_accepted_update", "update_stale"]);
function unavailableReason(error) {
  if (error?.response?.status !== 409) return null;
  const code = error.response.data?.detail?.code;
  return excludedWork.has(code) || code === "no_audience" ? code : null;
}
const nonempty = value => typeof value === "string" && Boolean(value.trim());
const count = value => Number.isInteger(value) && value >= 0;
const hasOwnerId = person => nonempty(person?.user_id);
const ownerLabel = person => nonempty(person.name) ? person.name : "Name unavailable";
const noop = () => {};
const noSubscription = () => noop;
const sessionVersion = () => sessionIdentity?.version() ?? 0;
export function usePublicationSession() {
  return useSyncExternalStore(subscribeAuthorityChanges || noSubscription, sessionVersion);
}

// Keep only the selected decision and the fields used to verify its receipt.
export function publicationChoice(row) {
  const brief = row?.completion?.brief_update;
  if (row?.state !== "completed" || brief?.state !== "accepted" || brief.stale) return null;
  const { id, horse_id, date, slot } = row;
  return { id, horse_id, date, slot, published: brief.published, acceptedAt: brief.decided_at ?? null,
    key: JSON.stringify([horse_id, id, date, slot, brief.decided_at, brief.decided_by_user_id, brief.text]) };
}

function validPreview(preview, work) {
  const effective = preview?.in_app_audience;
  return preview?.work_id === work.id && preview.date === work.date &&
    nonempty(preview.preview_version) && nonempty(preview.text) &&
    Array.isArray(preview.audience) && preview.audience.length > 0 && preview.audience.every(hasOwnerId) &&
    Array.isArray(effective?.owners) && effective.owners.every(hasOwnerId) &&
    Array.isArray(effective.wards) && effective.wards.every(ward => hasOwnerId(ward) && count(ward.guardian_count)) &&
    count(effective.reader_count) && effective.reader_count > 0;
}

function matchesPublication(receipt, work, preview) {
  return nonempty(receipt?.id) && receipt.work_id === work.id && receipt.horse_id === work.horse_id &&
    receipt.date === work.date && receipt.preview_version === preview.preview_version && receipt.text === preview.text &&
    Number.isInteger(receipt.revision) && receipt.revision >= 1 &&
    receipt.delivery?.state === "published" && receipt.delivery.visible_in_app === true &&
    receipt.delivery.notice === (preview.notice || "not_sent");
}

export function SelectedTrainingUpdate({ work, enrollmentContext, openerRef, onSignedOut, onClose, onExcluded, disabled = false,
  foreground = true, onPublicationChange = noop }) {
  const path = `/training-work/${encodeURIComponent(work.id)}/owner-update`;
  const { id, date } = work;
  const load = useCallback(async config => {
    let data;
    try {
      // FF-13-R009: this screen shows the goal line, so the preview and the publication carry it.
      ({ data } = await api.get(`${path}/preview`, { ...config, params: { ...config?.params, goals: "shown" } }));
    } catch (error) {
      const unavailable = unavailableReason(error);
      if (unavailable) return { unavailable };
      throw error;
    }
    if (!validPreview(data, { id, date })) throw new Error("Unconfirmed session preview");
    return { preview: data };
  }, [path, id, date]);
  const read = useProgramRead(load);
  const { idFor, reset } = useRequestIds();
  const [result, setResult] = useState(null);
  const outcome = useRef(null);
  const heading = useRef(null);
  const posting = useRef(false);
  const mounted = useRef(false);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useLayoutEffect(() => {
    if (read.status === "signedOut") onSignedOut();
  }, [read.status, onSignedOut]);
  useLayoutEffect(() => {
    if (!foreground) return;
    if (outcome.current) outcome.current.focus();
    else if (!result && openerRef?.current && openerRef.current.ownerDocument.activeElement === openerRef.current) {
      heading.current?.focus();
    }
  }, [foreground, result, read.status, openerRef]);

  const unavailable = result?.unavailable || read.data?.unavailable;
  useLayoutEffect(() => {
    // A terminal POST belongs to this selection even while the chooser is
    // checking access on a returning visit. Preview reads remain foreground-only.
    if ((foreground || result?.kind === "excluded") && read.status === "ready" && excludedWork.has(unavailable)) onExcluded?.();
  }, [foreground, result?.kind, read.status, unavailable, onExcluded]);
  const preview = unavailable ? null : result?.preview || read.data?.preview;
  // Only the dated work queue selected a specific acceptance before loading the preview.
  const decisionChanged = preview && work.acceptedAt !== undefined && work.acceptedAt !== (preview.brief_decided_at ?? null);
  const unresolved = result?.kind === "posting" || result?.kind === "unconfirmed";
  async function publish() {
    if (disabled || !foreground || posting.current || read.status !== "ready" || !preview || decisionChanged ||
        read.session !== sessionIdentity?.version()) return;
    const current = read.capture();
    const session = sessionIdentity?.version();
    const active = () => mounted.current && current() && session === sessionIdentity?.version();
    if (!active()) return;
    const version = preview.preview_version;
    const requestId = idFor([work.id, version]);
    posting.current = true;
    onPublicationChange("pending");
    setResult({ kind: "posting", preview });
    try {
      const { data } = await api.post(path, { request_id: requestId, preview_version: version, goals_shown: true }, read.requestConfig);
      if (!active()) return;
      if (!matchesPublication(data, work, preview)) throw new Error("Unconfirmed publication");
      setResult({ kind: "published", receipt: data });
      onPublicationChange("published");
    } catch (error) {
      if (!active()) return;
      const status = readFailure(error);
      const detail = error?.response?.data?.detail;
      const reason = unavailableReason(error);
      if (status === "signedOut") {
        onSignedOut();
      } else if (status === "refused") {
        setResult({ kind: "refused" });
        onPublicationChange(null);
      } else if (onExcluded && reason) {
        reset();
        if (excludedWork.has(reason)) {
          setResult({ kind: "excluded", unavailable: reason });
        } else {
          setResult({ kind: "unavailable", unavailable: reason });
          onPublicationChange(null);
        }
      } else if (error?.response?.status === 409 || error?.response?.status === 422) {
        reset();
        const fresh = detail?.code === "preview_changed" && validPreview(detail.current, work) &&
          detail.current.preview_version !== version ? detail.current : null;
        setResult({ kind: "changed", preview: fresh });
        if (!fresh) read.retry();
        onPublicationChange(null);
      } else {
        setResult({ kind: "unconfirmed", preview });
      }
    } finally {
      posting.current = false;
    }
  }

  if (!foreground) return null;

  let content;
  if (read.status !== "ready") {
    content = <ProgramReadStatus read={read} name="The preview" unavailable="This preview is unavailable." />;
  } else if (result?.kind === "published") {
    content = <>
      <p ref={outcome} tabIndex={-1} role="status">Update published in EquineSync.</p>
      {result.receipt.delivery.notice === "not_sent" && <p>No notice was sent.</p>}
    </>;
  } else if (result?.kind === "refused") {
    content = <p ref={outcome} tabIndex={-1} role="status">This preview is unavailable.</p>;
  } else if (!preview) {
    content = <p ref={outcome} tabIndex={-1} role="status">This update is no longer ready to preview.</p>;
  } else if (decisionChanged) {
    content = <p ref={outcome} tabIndex={-1} role="status">The accepted update changed. Return to the queue to review the current session.</p>;
  } else if (unresolved) {
    content = <>
      <p>Session {work.slot} · {work.date}</p>
      {result.kind === "posting" ? <p role="status">Publishing update…</p> : <>
        <p ref={outcome} tabIndex={-1} role="alert">
          Publication could not be confirmed. Retry this publication to check its result.
        </p>
        <button type="button" className="btn-primary min-h-[44px]" disabled={disabled} onClick={publish}>Retry publication</button>
      </>}
    </>;
  } else {
    const audience = preview.in_app_audience;
    content = <>
      {result?.kind === "changed" && <p ref={outcome} tabIndex={-1} role="status">
        The update or its audience changed. Review this preview before publishing.
      </p>}
      <h3 ref={heading} tabIndex={openerRef ? -1 : undefined} className="font-display text-xl">Update Preview</h3>
      <p className="whitespace-pre-wrap">{preview.text}</p>
      {goalLine(preview.goals) && <p>Training goals shown with it: {goalLine(preview.goals)}</p>}
      <h4 className="font-medium">Who Can Read</h4>
      {audience.owners.length > 0 ? <ul aria-label="Eligible owners">{audience.owners.map(person =>
        <li key={person.user_id}>{ownerLabel(person)}</li>)}</ul> : <p>No owners are eligible to read this update directly.</p>}
      {audience.wards.length > 0 && <ul aria-label="Eligible guardians by child">{audience.wards.map(person =>
        <li key={person.user_id}>{ownerLabel(person)}’s eligible guardians: {person.guardian_count}</li>)}</ul>}
      <p>Eligible readers: {audience.reader_count}</p>
      <Cadence value={preview.cadence} />
      {preview.will_send_notice === false && <p>No routine notice accompanies publication.</p>}
      {preview.notice === "per_reader_choice" && <p>Routine email follows each reader’s choice of each update, a daily digest or no email.</p>}
      <button type="button" className="btn-primary min-h-[44px]" disabled={disabled} onClick={publish}>Publish update</button>
    </>;
  }
  return <section aria-label="Selected update preview" className="space-y-2 border-l-2 border-equine-hairline pl-4">
    {enrollmentContext && preview && read.status === "ready" && result?.kind !== "refused" && <p>{enrollmentContext}</p>}
    {content}
    {onClose && !unresolved && <button type="button" className="btn-secondary min-h-[44px]" onClick={onClose}>Close preview</button>}
  </section>;
}

export default function WorkUpdatePublication({ work, foreground, disabled, otherPending, onSignedOut, retain }) {
  const [status, setStatus] = useState("closed");
  const opener = useRef(null);
  const close = () => { setStatus("closed"); opener.current?.focus(); };
  const published = status === "published";
  const ready = !work.published;
  function publicationChanged(phase) {
    setStatus(phase || "settled");
    if (phase === "pending" || phase === "published") {
      retain({ ...work, pending: phase === "pending" });
    } else {
      retain(held => held?.key === work.key ? null : held);
    }
  }
  // A marker can close an unsubmitted preview, but a submitted command has its own outcome.
  if (!ready && status === "open") return null;
  return <>
    {foreground && ready && !published && status !== "pending" && <button ref={opener} type="button" className="btn-secondary min-h-[44px]" disabled={disabled}
      aria-expanded={status === "open" || status === "settled"} onClick={() => setStatus("open")}>Preview owner update</button>}
    {status !== "closed" && <SelectedTrainingUpdate work={work} foreground={foreground} disabled={disabled || otherPending || (!ready && status === "settled")}
      onSignedOut={onSignedOut}
      onClose={published ? undefined : close} onPublicationChange={publicationChanged} />}
  </>;
}
