// FF-07-R009: a ledger share opens here, signed in, instead of the raw API address (which has no token and answers 401).
// The server decides what's shown, redactions included: this page lays out every section it's given, empty ones too, as
// the no-hide rule says material records are always part of a share, and never fills a gap.
import React, { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, fmtDate } from "../lib/api";
import BackLink from "../components/BackLink";
import UnavailableState from "../components/UnavailableState";
import { visitBy } from "../lib/visitAttribution";
import { CorrectionHistory, CorrectionLabel, INJURY_FIELDS, VET_FIELDS } from "../components/ClinicalCorrection";

// FF-07-R009: a preview's home is the horse's page its grantor opens, so its title returns there and a preview opened by
// a deep link has a way Back. Only the owner side previews (a grantor, from the horse's Ledger access); the roles are
// App.js's: the owner page's, and the horse directory's staff. A recipient (a buyer, a provider, a trainer elsewhere)
// may have no page for this horse at all, so they get no guessed link: Back is where they came from.
const OWNER_SIDE = ["horse_owner", "parent", "rider"];
const STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
const horsePageFor = (role, horseId) => (OWNER_SIDE.includes(role) ? `/owner/horses/${encodeURIComponent(horseId)}`
  : STAFF.includes(role) ? `/horses/${encodeURIComponent(horseId)}` : null);

// core/horse_ledger_grants.REDACTIONS: the only things a grantor may withhold.
const REDACTION_LABELS = { owner_identity: "Owner identity", billing_identity: "Billing and insurance identity",
  emergency_contacts: "Emergency contacts" };
// [heading, the view's rows, the key of its entry in view.sections, shown only when the server sends it]
const LISTS = [
  ["Medications", (v) => v.health?.medications, "medications"],
  ["Vet records", (v) => v.health?.vet_records, "vet_records"],
  ["Injuries", (v) => v.health?.injuries, "injuries"],
  ["Wellness checks", (v) => v.health?.wellness, "wellness"],
  ["Farrier history", (v) => v.farrier_history, "farrier_history"],
  // Founder 14a: sent only with PROVIDER_FEATURES=visit_attribution on; without it there is no such section to show.
  ["Provider visits", (v) => v.provider_visits, "provider_visits", true],
  ["Provider visit notes", (v) => v.provider_visit_notes, "provider_visit_notes"],
  ["Daily checks", (v) => v.daily_checks, "daily_checks"],
  ["Open alerts", (v) => v.alerts, "alerts"],
  ["Equipment", (v) => v.equipment, "equipment"],
  ["Service providers", (v) => v.service_providers, "service_providers"],
];
const TITLE_FIELDS = ["name", "title", "label", "item_name", "provider_name", "alert_type", "check_type", "service_type", "type", "category", "kind"];
const DATE_FIELDS = ["date", "completed_at", "checked_at", "last_seen_at", "first_seen_at", "created_at", "start_date", "occurred_at",
  "last_service_date"];
const DETAIL_FIELDS = ["severity", "brand", "size", "dosage", "frequency", "description", "notes", "summary", "status", "vet_name", "farrier_name"];
// A wellness check's scores, which have no title of their own.
const SCORE_FIELDS = ["appetite", "water_intake", "energy", "coat_quality"];
const first = (row, fields) => fields.map((f) => row?.[f]).find((value) => typeof value === "string" && value.trim());
// A stored code ("owner_identity", "hoof_check") reads as words.
const words = (text) => (/^[a-z][a-z0-9_]*$/.test(text) ? (text.charAt(0).toUpperCase() + text.slice(1)).replace(/_/g, " ") : text);
// Each field keeps its name, and a switch reads as its name when on and is left out when off.
const describe = (value) => {
  if (value == null || value === "" || value === false) return "";
  if (value === true) return "Yes";
  if (typeof value !== "object") return words(String(value));
  if (Array.isArray(value)) return value.map(describe).filter(Boolean).join(", ");
  return Object.entries(value).map(([key, inner]) => {
    if (inner === true) return words(key);
    const text = describe(inner);
    return text ? `${words(key)}: ${text}` : "";
  }).filter(Boolean).join(" · ");
};
// Provider visit notes are part of a share only when the horse's owner (or a minor owner's guardian who can share for them) gives it
// (the founder, 31 Oct 2026; the lead, 15 Nov 2026). The server marks the section owner_only on every other share.
const OWNER_ONLY = "Not included: only a share from the horse's owner (or a minor owner's guardian who can share for them) includes provider visit notes.";
// A preview that leaves the notes out says the recipient sees them, in the tense the share's state needs.
const NOTES_PREVIEW_WITHHELD = {
  now: { banner: "This share also includes the provider visit notes", section: "sees this section" },
  ended: { banner: "It also showed the provider visit notes", section: "saw this section" },
  later: { banner: "It is set to include the provider visit notes", section: "is set to see this section" },
  // Held: keeping it may restore it, leave it pending or waiting on a listing, or find it expired, so only a condition.
  held: { banner: "In effect, it would also include the provider visit notes", section: "would see this section if this share were in effect" },
};
const withheldCopy = (state) => NOTES_PREVIEW_WITHHELD[
  ["revoked", "expired"].includes(state) ? "ended" : state === "held_for_new_owner_review" ? "held" : ["pending", "not_listed"].includes(state) ? "later" : "now"];
const SHARE_STATE_COPY = {
  revoked: "This share has ended, so the person you shared it with no longer sees it. This is what it showed.",
  expired: "This share has expired, so the person you shared it with no longer sees it. This is what it showed.",
  pending: "This share hasn't started yet, so nobody sees it until the person accepts. This is what they'll see.",
  not_listed: "The horse isn't listed now, so this buyer's share is paused until it is. This is what they'll see.",
  // core/transfer_grant_review: a held share gives nothing until the new owner keeps or ends it.
  held_for_new_owner_review: "The horse changed owners, so this share is paused while the new owner reviews it, and nobody sees it meanwhile. This is what it would show if it were in effect.",
};

function Row({ row }) {
  const title = words(first(row, TITLE_FIELDS) || "Record");
  const when = first(row, DATE_FIELDS);
  const due = typeof row?.next_due_date === "string" && row.next_due_date ? `next due ${fmtDate(row.next_due_date)}` : null;
  const scores = SCORE_FIELDS.filter((f) => typeof row?.[f] === "number").map((f) => `${words(f)} ${row[f]}`);
  const details = [...DETAIL_FIELDS.filter((f) => typeof row?.[f] === "string" && row[f].trim() && words(row[f]) !== title)
    .map((f) => words(row[f])), ...scores, ...(due ? [due] : []),
    ...(row?.attribution && typeof row.follow_up_due === "string" && row.follow_up_due ? [`follow up by ${fmtDate(row.follow_up_due)}`] : []),
    ...(row?.attribution ? [visitBy(row)] : [])];   // 14a: who made it and their practice, or "not recorded"
  return (
    <li className="py-2 border-b border-equine-hairline last:border-0">
      <div className="text-equine-ink">{title}{when ? <span className="text-equine-inkMuted"> · {fmtDate(when)}</span> : null}<CorrectionLabel row={row} /></div>
      {details.length > 0 && <div className="text-[13px] text-equine-inkMuted">{details.join(" · ")}</div>}
      {/* FF-06-R008-A: a share carries each earlier version's values and date, never the reason or who. */}
      <CorrectionHistory row={row} fields={[...VET_FIELDS, ...INJURY_FIELDS]} />
    </li>
  );
}

function Section({ title, testid, children }) {
  return (
    <section className="equine-card p-4" data-testid={testid}>
      <h2 className="font-display text-xl text-equine-ink mb-2">{title}</h2>
      {children}
    </section>
  );
}

const testidOf = (label) => `ledger-view-${label.toLowerCase().replace(/ /g, "-")}`;
const NONE = <p className="text-[13px] text-equine-inkMuted">None recorded.</p>;

export default function GrantedLedgerView() {
  const { horseId } = useParams();
  const { user } = useAuth() || {};
  const [params] = useSearchParams();
  const grantId = params.get("grant_id");
  const [view, setView] = useState(null);
  const home = view?.preview ? horsePageFor(user?.role, horseId) : null;
  const [state, setState] = useState("loading");   // loading | ready | unavailable | failed
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    setState("loading");
    api.get(`/horses/${encodeURIComponent(horseId)}/ledger-view`, grantId ? { params: { grant_id: grantId } } : undefined)
      .then((r) => { if (live) { setView(r.data); setState("ready"); } })
      .catch((e) => { if (live) setState([403, 404].includes(e?.response?.status) ? "unavailable" : "failed"); });
    return () => { live = false; };
  }, [horseId, grantId, attempt]);

  if (state === "loading") return <div className="p-6 text-equine-inkMuted" data-testid="ledger-view-loading">Loading…</div>;
  if (state === "unavailable") {
    return <div className="max-w-3xl mx-auto px-4 py-8"><BackLink /><UnavailableState testid="ledger-view-unavailable"
      message="This ledger share has ended, or it isn't yours to open." /></div>;
  }
  if (state === "failed") {
    return (
      <div className="max-w-3xl mx-auto px-4 py-8 space-y-3" data-testid="ledger-view-failed">
        <BackLink />
        <p role="alert" className="text-equine-ink">This ledger couldn&apos;t be loaded.</p>
        <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
      </div>
    );
  }
  const name = view?.identity?.name || "This horse";
  const hidden = (view?.redactions_applied || []).map((key) => REDACTION_LABELS[key] || words(key));
  const profile = Object.entries(view?.care_profile || {}).filter(([, value]) => describe(value));
  const allergies = view?.health?.allergies || [];
  // owner_only on a preview that withholds the notes: the share includes them, only this preview leaves them out.
  const ownerOnly = Boolean(view?.sections?.provider_visit_notes?.owner_only) && !view?.preview_notes_withheld;
  return (
    <div className="max-w-3xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="ledger-view-page">
      <BackLink fallback={home} />
      <header className="space-y-1">
        <div className="label-eyebrow">{view?.preview ? "Preview of a ledger share" : "Shared ledger"}</div>
        <h1 className="text-3xl font-serif text-equine-ink">{home
          ? <Link to={home} title="Open this horse's page" data-testid="feature-home-title"
            className="rounded-sm hover:underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4">{name}</Link>
          : name}</h1>
        {view?.preview && (
          <p className="text-[13px] text-equine-inkMuted" data-testid="ledger-view-preview">
            {SHARE_STATE_COPY[view.share_state] || "This is what the person you shared it with sees."}
            {view.preview_notes_withheld && ` ${withheldCopy(view.share_state).banner}, which only the horse's owner (or a minor owner's guardian who can share for them) can preview.`}
          </p>
        )}
        {view?.generated_at && <p className="text-[13px] text-equine-inkMuted">As of {fmtDate(view.generated_at)}</p>}
      </header>
      <div className="equine-card p-4 text-[13px] text-equine-ink space-y-1" data-testid="ledger-view-notice">
        <p>{view?.material_records_notice}</p>
        <p className="text-equine-inkMuted">{hidden.length ? `Hidden in this share: ${hidden.join(", ")}.` : ownerOnly ? "Nothing else is hidden in this share." : "Nothing is hidden in this share."}</p>
      </div>
      <Section title="Care profile" testid="ledger-view-care-profile">
        {profile.length ? (
          <dl className="space-y-1 text-[13px]">
            {profile.map(([key, value]) => (
              <div key={key}><dt className="inline text-equine-ink">{words(key)}: </dt><dd className="inline text-equine-inkMuted">{describe(value)}</dd></div>
            ))}
          </dl>
        ) : NONE}
      </Section>
      <Section title="Allergies" testid="ledger-view-allergies">
        {allergies.length ? <p className="text-[13px] text-equine-ink">{describe(allergies)}</p> : NONE}
      </Section>
      {LISTS.map(([label, pick, key, onlyWhenSent]) => {
        const rows = pick(view || {});
        if (onlyWhenSent && rows === undefined) return null;
        const section = view?.sections?.[key];
        return (
          <Section key={label} title={label} testid={testidOf(label)}>
            {Array.isArray(rows) && rows.length ? <ul>{rows.map((row, i) => <Row key={row?.id || i} row={row} />)}</ul>
              : section?.owner_only ? (
                <p className="text-[13px] text-equine-inkMuted" data-testid={`${testidOf(label)}-owner-only`}>
                  {view?.preview_notes_withheld
                    ? `Not shown in your preview. The person this share is with ${withheldCopy(view.share_state).section}.` : OWNER_ONLY}
                </p>
              ) : NONE}
            {section?.truncated && (
              <p className="text-[13px] text-equine-inkMuted mt-2" data-testid={`${testidOf(label)}-truncated`}>
                Showing {section.shown} records. More are recorded than this share shows.
              </p>
            )}
          </Section>
        );
      })}
    </div>
  );
}
