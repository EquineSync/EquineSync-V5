import { newOperationId } from "../lib/providerVisits";
import React, { useCallback, useLayoutEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { PageHeader } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { useAuth } from "../context/AuthContext";
import useWidgetRead from "../hooks/useWidgetRead";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api } from "../lib/api";
import { readFailure } from "../lib/readFailure";

export const words = value => typeof value === "string" ? value.replaceAll("_", " ") : "";
export const wallTime = value => value?.replace("T", " ") || "Not set";
const available = answer => typeof answer?.available === "boolean" ? answer : null;

const versionConflicts = new Set(["trip_changed", "duties_changed", "result_changed", "itinerary_changed",
  "stabling_changed", "estimate_changed", "fee_terms_changed", "limit_changed"]);
const validationMessages = new Map([
  ["placing cannot be greater than class_size.", "The placing cannot be greater than the class size."],
  ["source.reference is required.", "Enter the source reference."],
  ["outcome must be completed, eliminated, retired or did_not_start.", "Choose the recorded result outcome."],
  ["Record loading for a horse on this trip.", "Choose a horse on this trip before recording loading."],
  ["Departure and arrival are recorded for the whole trip.", "Record departure or arrival for the whole trip."],
]);
const refusals = {
  agreement_in_use: "Unassign this rider’s duties before withdrawing the agreement.",
  attendance_not_agreed: "This rider has not agreed to attend this part of the event.",
  attendance_not_asked: "This event does not ask for attendance.",
  duty_in_use: "An assigned or recorded duty prevents this plan change. Review the duties in that section.",
  duty_recorded: "This duty already has an outcome.",
  duty_unassigned: "Assign this duty before recording its outcome.",
  event_cancelled: "This event is cancelled.",
  event_not_running: "Results can be recorded only for an event that ran.",
  event_not_started: "The event has not started. Results can be recorded after it starts.",
  family_accepts_terms: "Only the family can accept the work-fee terms.",
  horse_loaded: "Record unloading before removing this horse from the trip.",
  no_result: "Record the result first.",
  no_rider_trainer: "This rider has no trainer at this barn now, so the limit can’t be shared. Save it without sharing.",
  not_entered: "Only an entered pair can have a result.",
  observation_not_correctable: "Choose a current observation of the same kind and horse.",
  section_off: "This duty section is switched off.",
  too_many_observations: "The trip has reached its observation limit.",
  trip_cancelled: "The trip was cancelled when you submitted this change.",
  trip_departed: "A recorded departure prevented your earlier change.",
};

// Each section reads the server's own switch, event permission and view in that order.
function Read({ path, pick, scope, label, children }) {
  const { lock, requestConfig } = scope;
  const [read, retry] = useWidgetRead(path, pick, requestConfig);
  useLayoutEffect(() => { if (read.status === "signedOut") lock(); }, [read.status, lock]);
  if (read.status === "signedOut") return null;
  if (read.status === "refused") return <p role="status">{label} is unavailable.</p>;
  if (read.status === "failed") return <div role="alert">{label} could not be loaded.{" "}
    <button className="btn-secondary" type="button" disabled={read.retrying} onClick={retry}>Try again</button></div>;
  if (read.status !== "answered") return <p role="status">Loading {label.toLowerCase()}…</p>;
  return children(read.rows);
}

function FocusOutcome({ children }) {
  const ref = useRef(null);
  useLayoutEffect(() => { ref.current?.focus(); }, []);
  return <div role="status" tabIndex={-1} ref={ref}>{children}</div>;
}

function VerifyChange({ data, recovery, settle, busy, reread }) {
  const state = recovery.verify(data);
  useLayoutEffect(() => {
    if (state === "confirmed" || state === "changed") settle(data, state);
  }, [data, state, settle]);
  if (state === "confirmed" || state === "changed") return null;
  return <fieldset disabled={busy} className="flex flex-wrap gap-3">
    <button type="button" className="btn-secondary" onClick={reread}>Check current status</button>
    {state === "unconfirmed" && <button type="button" className="btn-primary" onClick={recovery.repeat}>{recovery.retryLabel}</button>}
  </fieldset>;
}

function Section({ base, event, spec, scope, refreshEvent, setNotice }) {
  const [revision, refresh] = useState({ number: 0, tripRefusal: null });
  const [saved, setSaved] = useState(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(false);
  const [recovery, setRecovery] = useState(null);
  const pending = useRef(false);
  const attempts = useRef(new Map());
  const pick = useCallback(answer => {
    if (!spec.valid(answer, event, revision.tripRefusal)) return null;
    return spec.project ? spec.project(answer, event) : answer;
  }, [spec, event, revision.tripRefusal]);
  const settle = useCallback((data, state) => {
    attempts.current.delete(recovery.key);
    setSaved(data);
    setRecovery(null);
    setNotice({ message: state === "confirmed" ? recovery.success : recovery.changed });
  }, [recovery, setNotice]);
  const reread = () => refresh(value => ({ ...value, number: value.number + 1 }));
  async function write(method, suffix, body, success, versioned = true, verification) {
    if (pending.current || scope.locked) return false;
    const current = scope.capture();
    const key = JSON.stringify([method, suffix, body]);
    const ids = attempts.current;
    if (versioned && !ids.has(key)) ids.set(key, newOperationId());
    pending.current = true;
    setBusy(true);
    setNotice(null);
    try {
      const payload = versioned ? { ...body, request_id: ids.get(key) } : body;
      const { data } = await api[method](base + suffix, payload, scope.requestConfig);
      if (!current()) return false;
      const confirmed = pick(data);
      if (!confirmed || (verification && verification.verify(confirmed) !== "confirmed")) throw new Error("Unverified response");
      ids.delete(key);
      setRecovery(null);
      setSaved(confirmed);
      setNotice({ message: success });
      return true;
    } catch (error) {
      if (!current()) return false;
      const kind = readFailure(error);
      if (kind === "signedOut") { scope.lock(); return false; }
      if (kind === "refused") { setSaved(null); setRefused(true); return false; }
      const status = error?.response?.status;
      if (status >= 400 && status < 500 && !verification) ids.delete(key);
      if (status === 409) {
        const code = error.response.data?.detail?.code;
        const tripStateChanged = code === "trip_departed" || code === "trip_cancelled";
        if (code === "event_cancelled") {
          setNotice({ message: "This event is cancelled. Any unsaved form entries were cleared." });
          refreshEvent(value => value + 1);
        } else if (tripStateChanged || versionConflicts.has(code)) {
          const tripRefusal = tripStateChanged ? { code, suffix, version: body.version } : null;
          const message = tripRefusal ? refusals[code] : "This event changed. Review the latest details before trying again.";
          setSaved(null);
          refresh(value => ({ number: value.number + 1, tripRefusal }));
          setNotice({ message: message + " Any unsaved form entries were cleared." });
        } else {
          const message = Object.prototype.hasOwnProperty.call(refusals, code) ? refusals[code] : "This change could not be applied. Review the details before trying again.";
          setNotice({ message });
        }
      } else if (status === 422) {
        const explanation = error.response.data?.detail;
        setNotice({ message: validationMessages.get(explanation) || "Check the values and try again." });
      } else if (verification && (!status || status === 408 || status >= 500)) {
        setSaved(null);
        setRecovery({ ...verification, key, success, repeat: () => write(method, suffix, body, success, versioned, verification) });
        setNotice({ message: verification.uncertain });
        reread();
      } else setNotice({ message: "The change could not be confirmed. You can try again." });
      return false;
    } finally {
      if (current()) { pending.current = false; setBusy(false); }
    }
  }
  if (refused) return <FocusOutcome>{spec.title} is unavailable.</FocusOutcome>;
  const View = spec.View;
  return <>
    <Read key={revision.number} path={base + spec.path} pick={pick} scope={scope} label={spec.title}>
      {data => recovery ? <VerifyChange {...{ data, recovery, settle, busy, reread }} />
        : <fieldset className="min-w-0 space-y-5 [&_label]:grid [&_label]:gap-1 [&_input]:border [&_select]:border [&_textarea]:border [&_input]:p-2 [&_select]:p-2 [&_textarea]:p-2" disabled={busy}><legend className="sr-only">{spec.title}</legend>
        <View event={event} data={saved || data} write={write} busy={busy} scope={scope} />
      </fieldset>}
    </Read>
  </>;
}

function Workspace({ id, spec }) {
  const scope = useOperationalContext();
  const base = "/training-events/" + encodeURIComponent(id);
  const [eventRevision, refreshEvent] = useState(0);
  const [notice, setNotice] = useState(null);
  const outcome = useRef(null);
  useLayoutEffect(() => { if (notice) outcome.current?.focus(); }, [notice]);
  const pickEvent = useCallback(answer => {
    if (answer?.id !== id || typeof answer.can_manage !== "boolean" || typeof answer.title !== "string" ||
      typeof answer.status !== "string" || (eventRevision > 0 && answer.status !== "cancelled")) return null;
    const rows = answer.can_manage ? answer.entries : answer.my_entries;
    const validRows = Array.isArray(rows) && rows.every(row => typeof row?.id === "string" &&
      typeof row.rider_id === "string" && typeof row.state === "string" &&
      [row.horse_id, row.rider_name, row.horse_name].every(value => value == null || typeof value === "string"));
    return validRows ? answer : null;
  }, [id, eventRevision]);
  if (scope.locked) return <FocusOutcome><SignInAgain testid="event-section" /></FocusOutcome>;
  return <main className="max-w-5xl space-y-4">
    <Link className="underline" to={base}>Back to event</Link>
    {notice && <p className="py-2" ref={outcome} role="status" tabIndex={-1}>{notice.message}</p>}
    <Read path="/training-events/capabilities" pick={available} scope={scope} label={spec.title}>{cap =>
      cap.available && (!spec.switch || cap[spec.switch] === true)
        ? <Read key={eventRevision} path={base} pick={pickEvent} scope={scope} label="Event">{event => <>
          <PageHeader title={spec.title} subtitle={event.title} />
          {event.status === "cancelled" && <p>This event is cancelled.</p>}
          <Section {...{ base, event, spec, scope, refreshEvent, setNotice }} />
        </>}</Read>
        : <p role="status">{spec.title} is unavailable.</p>}
    </Read>
  </main>;
}

export default function EventSectionPage({ spec, allowed = true }) {
  const { eventId } = useParams();
  const { user } = useAuth();
  if (!allowed || !eventId || !spec) return <p role="status">This event section is unavailable.</p>;
  const identity = [user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id, user?.role, user?.platform_role, user?.minor_status, eventId, spec.path];
  return <Workspace key={JSON.stringify(identity)} id={eventId} spec={spec} />;
}
