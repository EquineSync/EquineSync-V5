import React, { useId, useRef, useState, useSyncExternalStore } from "react";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api, fmtDate, subscribeAuthorityChanges } from "../lib/api";
import { ADMIN_ROLES } from "../lib/permissions";
import { Card, StatusPill } from "./Primitives";

const FINDINGS = {
  match: { label: "Match", tone: "success" },
  gap: { label: "Gap", tone: "warning" },
  unsettled: { label: "Unsettled", tone: "neutral" },
};

const MESSAGES = {
  completed_on_current_version: "Completed on a current template version.",
  completed_on_template_of_unknown_version: "The completed request’s template version is unknown.",
  completed_on_another_template_at_or_above_current_version: "Completed on a different template at or above the current version.",
  completed_only_on_superseded_version: "Completed only on a superseded template version.",
  completed_request_older_than_template_term: "The completion is older than the template’s renewal period.",
  completed_request_older_than_barn_renewal_interval: "The completion is due for renewal under the barn’s interval.",
  completed_request_older_than_yearly_default: "The completion is due for renewal under the yearly default.",
  request_past_its_expiry_date: "The incomplete request is past its expiry date.",
  request_awaiting_completion: "The request is awaiting completion.",
  request_not_completed: "The request was not completed.",
  no_request: "No request is on file for the current template.",
  agreement_term_ended: "The recorded agreement term ended.",
  agreement_term_not_started: "The recorded agreement term has not started.",
  no_boarding_term_in_force: "No recorded boarding term is in force.",
  overlapping_boarding_terms: "More than one recorded boarding term is in force.",
  agreement_term_not_recorded: "Term not recorded.",
  completion_evidence_callback_only: "A provider notification reports completion. Signed-copy verification is unconfirmed.",
  completion_evidence_provider_lookup_only: "Provider lookup reports completion. Signed-copy verification is unconfirmed.",
  request_expiry_date_passed_meaning_unsettled: "The request’s expiry date passed. The records do not establish what that date means for the completed document.",
  completion_time_unknown_expiry_unsettled: "The completion time is unknown, so renewal cannot be determined.",
  several_active_templates_at_current_version: "Several active templates share the current version.",
  age_unknown_guardian_requirement_unsettled: "Age is unknown, so the guardian requirement cannot be determined.",
  request_status_needs_attention: "A request’s status needs attention.",
  age_unknown: "The member’s age status is unknown.",
  no_active_templates_in_barn: "No active templates were found for this review.",
  // #1588: the emergency veterinary care authorization covers one horse in one ownership period.
  form_from_an_earlier_ownership: "The horse has changed owners since this was signed. Send a new one.",
  form_names_no_horse: "Signed before forms named a horse. Send a new one.",
  owns_no_horse_here: "The member owns no current horse at this barn, so this form covers no horse.",
};

const words = value => String(value ?? "").replaceAll("_", " ");
const explain = (code, messages) => messages?.[code] || MESSAGES[code] || words(code);
const currentBarn = () => activeBarn?.get() || null;
const subscribe = listener => subscribeAuthorityChanges?.(listener) || (() => {});

function Qualifications({ codes, messages, reason }) {
  const extra = (codes || []).filter(code => code !== reason);
  return extra.length > 0 && (
    <ul className="mt-1 list-disc pl-5">
      {extra.map(code => <li key={code}>{explain(code, messages)}</li>)}
    </ul>
  );
}

function Term({ term }) {
  if (!term) return null;
  return (
    <div className="break-words">
      <p>Recorded term: {term.effective_from} through {term.effective_through} ({words(term.status)}).</p>
      {term.version_id && <p>Signed-text version {term.version_id}{term.request_id && ` · request ${term.request_id}`}</p>}
    </div>
  );
}

function Source({ source }) {
  return (
    <li className="break-words">
      {source.kind === "document_template"
        ? <span>Template {source.id} · version {source.version}</span>
        : <span>Request {source.id}{source.status && ` · ${words(source.status)}`}
          {source.template_id && ` · template ${source.template_id}`}</span>}
      {source.status_changed_at && <p>Status changed {fmtDate(source.status_changed_at)}</p>}
      {source.updated_at && <p>Record updated {fmtDate(source.updated_at)}</p>}
      {source.expires_at && <p>Request expiry date {fmtDate(source.expires_at)}</p>}
      {source.signed_copy_test && <p>Test signed copy</p>}
      {source.provider_completion_evidence === "signed_copy_verified" && <p>Signed copy verified</p>}
      <Term term={source.agreement_term} />
      <Qualifications codes={source.uncertain} />
    </li>
  );
}

function Horses({ horses }) {
  const heading = useId();
  if (!horses?.length) return null;
  return (
    <div className="text-sm">
      <h4 id={heading} className="font-semibold">Horses</h4>
      <ul aria-labelledby={heading} className="mt-1 list-disc space-y-2 pl-5">
        {horses.map(horse => {
          const finding = FINDINGS[horse.finding];
          return (
            <li key={horse.horse_id} className="break-words">
              <div className="flex flex-wrap items-center gap-2">
                <span>{horse.horse_name || horse.horse_id}</span>
                {finding && <StatusPill tone={finding.tone}>{finding.label}</StatusPill>}
              </div>
              <p>{explain(horse.reason, horse.uncertainty_messages)}</p>
              <Qualifications codes={horse.uncertain} messages={horse.uncertainty_messages} reason={horse.reason} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function Findings({ review }) {
  return (
    <div className="mt-4 space-y-3" aria-live="polite">
      <p className="break-words">Member {review.subject_user_id} · Reviewed {fmtDate(review.as_of)}</p>
      <p>{review.summary.matched} matched · {review.summary.gaps} gaps · {review.summary.unsettled} unsettled</p>
      <Qualifications codes={review.uncertain} />
      {review.items.length === 0 && <p>No paperwork requirements were returned for this member.</p>}
      {review.items.map(item => {
        const finding = FINDINGS[item.finding];
        return (
          <article key={item.document_type} className="space-y-2 border-t border-equine-hairline pt-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-semibold break-words">{item.display_name}</h3>
              {finding && <StatusPill tone={finding.tone}>{finding.label}</StatusPill>}
            </div>
            <p>{explain(item.reason, item.uncertainty_messages)}</p>
            {item.superseded_versions?.length > 0 && (
              <p>Completed on template {item.superseded_versions.length === 1 ? "version" : "versions"} {item.superseded_versions.join(", ")}.</p>
            )}
            <Qualifications codes={item.uncertain} messages={item.uncertainty_messages} reason={item.reason} />
            <Term term={item.agreement_term} />
            <Horses horses={item.horses} />
            {item.sources.length > 0 && (
              <div className="text-sm">
                <h4 className="font-semibold">Source records</h4>
                <ul className="mt-1 list-disc space-y-2 pl-5">
                  {item.sources.map(source => <Source key={`${source.kind}:${source.id}`} source={source} />)}
                </ul>
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}

function ReviewPanel() {
  const heading = useId();
  const input = useId();
  const [subject, setSubject] = useState("");
  const [review, setReview] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const reads = useRef(0);
  const scope = useOperationalContext();

  const changeSubject = event => {
    reads.current += 1;
    setSubject(event.target.value);
    setReview(null);
    setPending(false);
    setError("");
  };

  const load = async event => {
    event.preventDefault();
    const id = subject.trim();
    if (!id || scope.locked) return;
    const attempt = ++reads.current;
    const inScope = scope.capture();
    const latest = () => attempt === reads.current && inScope();
    setReview(null);
    setError("");
    setPending(true);
    try {
      const { data } = await api.get(`/paperwork-review/${encodeURIComponent(id)}`, scope.requestConfig);
      if (!latest()) return;
      if (data?.subject_user_id !== id || data.barn_id !== scope.barnId) {
        setError("The review could not be confirmed for this member and barn.");
      } else {
        setReview(data);
      }
    } catch (failure) {
      if (!latest()) return;
      if (failure?.response?.status === 404) setError("This person is not a current member of this barn.");
      else if (failure?.response?.status === 403) setError("This account can’t access paperwork review for this barn.");
      else setError("Paperwork review couldn’t be loaded. Try again.");
    } finally {
      if (latest()) setPending(false);
    }
  };

  if (scope.locked) return null;
  return (
    <Card hover={false} className="mb-6" role="region" aria-labelledby={heading}>
      <h2 id={heading} className="font-display text-2xl">Paperwork Review</h2>
      <p className="mt-1 text-sm text-equine-inkMuted">Review the records on file for one current barn member.</p>
      <form onSubmit={load} className="mt-4 flex flex-wrap items-end gap-3">
        <div className="min-w-0">
          <label htmlFor={input} className="mb-1 block text-sm">Barn member user ID</label>
          <input id={input} value={subject} onChange={changeSubject} required autoComplete="off"
            className="w-full rounded-lg border border-equine-hairline bg-equine-soft px-3 py-2" />
        </div>
        <button type="submit" className="btn-secondary" disabled={!subject.trim()}>Review paperwork</button>
      </form>
      {pending && <p role="status" className="mt-3">Loading paperwork review…</p>}
      {error && <p role="alert" className="mt-3">{error}</p>}
      {review && <Findings review={review} />}
    </Card>
  );
}

export default function PaperworkReviewCard() {
  const { user } = useAuth() || {};
  const barn = useSyncExternalStore(subscribe, currentBarn);
  if (!user?.id || !ADMIN_ROLES.includes(user.role)) return null;
  const identity = [user.id, barn || user.barn_id || user.primary_barn_id, user.role, user.platform_role];
  return <ReviewPanel key={JSON.stringify(identity)} />;
}
