import React, { useCallback, useEffect, useState } from "react";
import { CircleDot, LockKeyhole, PlugZap } from "lucide-react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { FACILITY_READINESS_AREAS, readinessStatusFor } from "../lib/operationalProof";
import { readFailure } from "../lib/readFailure";
import { Card, StatusPill } from "./Primitives";
import SignInAgain from "./SignInAgain";

// FF-01-R003 (R003-2b): "Readiness cards state configured / awaiting review / unavailable, with an as-of time.
// Operational readiness is never inferred from setup completeness." The server reads each area's own source
// (GET /dashboard/readiness). The lead (22 Nov 2026): every state pill has words; green is on Configured only;
// horses, staff, owners, schedules and emergency contacts are counts, facts never configured; anything that could
// not be read is Unknown with an as-of time.
const SOURCE_AREAS = ["billing", "documents", "permissions"];
const STATE = {
  configured: { label: "Configured", tone: "success" },
  awaiting_review: { label: "Awaiting review", tone: "info" },
  unavailable: { label: "Unavailable", tone: "neutral" },
  unknown: { label: "Unknown", tone: "warning" },
};
const SOURCE_LABEL = { stripe_connect: "Stripe Connect", docusign: "DocuSign", platform: "EquineSync" };
const ICON = { billing: PlugZap, documents: PlugZap, permissions: LockKeyhole };
// A count is a fact: "3 horses on record", never a readiness state.
const NOUN = {
  horses: ["horse", "horses"],
  owners: ["owner", "owners"],
  staff: ["staff member", "staff members"],
  schedules: ["schedule", "schedules"],
  emergency_contacts: ["emergency contact", "emergency contacts"],
};
// The setup step's own status is said in plain words, never as a green "Done": a finished step is not readiness.
// The checklist is each person's own (routes/onboarding._progress_key), so the line says whose it is.
const SETUP_WORDS = {
  complete: "On your setup checklist: finished",
  in_progress: "On your setup checklist: in progress",
  pending: "On your setup checklist: not started",
};

const AsOf = ({ testid, label, at }) => (
  <p className="mt-2 text-[11.5px] text-equine-inkMuted" data-testid={testid}>
    {label} <time dateTime={at}>{at ? new Date(at).toLocaleString() : ""}</time>
  </p>
);

export default function FacilityReadinessPanel({ progress, steps = [], testid = "facility-readiness-panel" }) {
  // loading | answered (with data) | failed (with at) | refused | signedOut
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  // A change of person or barn (or a seal before a barn switch) clears what was shown; capture() then refuses every
  // answer begun before it, and the read that unmounted or was replaced, so only the newest read counts.
  const { capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const load = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    const current = capture();
    setRead({ status: "loading" });
    api.get("/dashboard/readiness", requestConfig)
      .then((r) => { if (current()) setRead({ status: "answered", data: r?.data || {} }); })
      .catch((err) => {
        if (!current()) return;
        // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended. What the panel showed is
        // cleared (no areas, no "Checked" time, no Try again), as on a refusal, and it says to sign in again.
        const kind = readFailure(err);
        if (kind === "signedOut") { setRead({ status: "signedOut" }); return; }
        setRead(kind === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
  }, [capture, requestConfig, attempt]);

  const sourceArea = (id) => {
    if (read.status === "answered") {
      const found = read.data?.areas?.[id];
      // Green needs its source's as-of time too: a state with no time is not known to be current.
      if (found && STATE[found.state] && found.as_of) return found;
      return { state: "unknown", words: "Could not be read", source: null, as_of: read.data?.as_of };
    }
    return read.status === "failed" ? { state: "unknown", words: "Could not be checked", source: null, as_of: read.at, failed: true } : null;
  };
  const countOf = (id) => {
    if (read.status === "answered") return read.data?.counts?.[id] || { count: null, as_of: read.data?.as_of };
    return read.status === "failed" ? { count: null, as_of: read.at } : null;
  };

  return (
    <Card hover={false} className="mb-8" data-testid={testid}>
      <div className="flex items-start justify-between gap-4 flex-wrap mb-5">
        <div>
          <div className="label-eyebrow mb-2">Setup progress</div>
          <h2 className="font-display text-3xl text-equine-ink leading-tight">Facility Readiness</h2>
          <p className="mt-2 text-[13px] leading-relaxed text-equine-inkMuted max-w-2xl">
            What each area's own source says now, with when it was checked.
          </p>
        </div>
        {/* FF-01-R003: setup steps finished is not operational readiness, so it carries no green ready claim. */}
        <StatusPill tone={progress?.completed ? "neutral" : "warning"}>
          {progress?.completed ? "Setup steps finished" : "Setup in progress"}
        </StatusPill>
      </div>
      {read.status === "failed" && (
        <div role="alert" className="text-equine-clay text-[13px] mb-3 flex items-center gap-3 flex-wrap" data-testid={`${testid}-failed`}>
          <span>Readiness could not be checked. Nothing below is known to be ready.</span>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={load}>Try again</button>
        </div>
      )}
      {read.status === "refused" && (
        <p role="status" className="text-equine-inkMuted text-[13px] mb-3" data-testid={`${testid}-refused`}>
          Readiness isn't available to you.
        </p>
      )}
      {read.status === "signedOut" && <SignInAgain testid={testid} />}
      {read.status !== "refused" && read.status !== "signedOut" && <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        {FACILITY_READINESS_AREAS.map((area) => {
          const setup = readinessStatusFor(area, progress, steps);
          const isSource = SOURCE_AREAS.includes(area.id);
          const Icon = ICON[area.id] || CircleDot;
          const found = isSource ? sourceArea(area.id) : null;
          const counted = !isSource ? countOf(area.id) : null;
          const countKnown = counted && Number.isInteger(counted.count);
          return (
            <div key={area.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4 min-h-[132px]" data-testid={`readiness-${area.id}`}>
              <div className="flex items-start justify-between gap-3 mb-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Icon className="w-3.5 h-3.5 text-equine-icy flex-shrink-0" strokeWidth={1.7} />
                  <div className="text-equine-ink text-[14px] truncate">{area.label}</div>
                </div>
                {found && <StatusPill tone={STATE[found.state].tone}>{STATE[found.state].label}</StatusPill>}
                {counted && !countKnown && <StatusPill tone={STATE.unknown.tone}>{STATE.unknown.label}</StatusPill>}
              </div>
              {read.status === "loading" && <p className="text-[12.5px] text-equine-inkMuted" role="status">Checking…</p>}
              {found && (
                <>
                  <p className="text-[12.5px] leading-relaxed text-equine-ink">{found.words}</p>
                  {area.id === "permissions" && <p className="mt-1 text-[12.5px] leading-relaxed text-equine-inkMuted">{area.proof}</p>}
                  <AsOf testid={`readiness-${area.id}-as-of`}
                    label={found.failed ? "Checked" : `From ${SOURCE_LABEL[found.source] || "its source"} as of`} at={found.as_of} />
                </>
              )}
              {counted && (
                <>
                  <p className="text-[12.5px] leading-relaxed text-equine-ink" data-testid={`readiness-${area.id}-count`}>
                    {countKnown ? `${counted.count} ${NOUN[area.id][counted.count === 1 ? 0 : 1]} on record` : "The count could not be read"}
                  </p>
                  <p className="mt-1 text-[12.5px] leading-relaxed text-equine-inkMuted">{area.proof}</p>
                  {SETUP_WORDS[setup] && (
                    <p className="mt-1 text-[11.5px] text-equine-inkMuted" data-testid={`readiness-${area.id}-setup`}>{SETUP_WORDS[setup]}</p>
                  )}
                  <AsOf testid={`readiness-${area.id}-as-of`} label={countKnown ? "As of" : "Checked"} at={counted.as_of} />
                </>
              )}
            </div>
          );
        })}
      </div>}
    </Card>
  );
}
