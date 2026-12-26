/**
 * The pilot-close scorecard (FF-45-R006; founder, 27 Oct 2026), a read-only section of Reports.
 *
 * Server: routes/pilot_close_scorecard.py and core/pilot_close_scorecard.py. GET /admin/pilot-close-scorecard is
 * 404 while PROVIDER_FEATURES omits `pilot_scorecard`, and only super_admin and platform_admin read it
 * (VIEWER_ROLES), on a privileged session. Every read writes an audit row, so other roles never ask and the section
 * reads it once per visit. It shows what the response says and nothing else: a criterion the app does not measure
 * says so and is never drawn as zero, and nothing here says the pilot is closed.
 */
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { activeBarn, api, fmtDate, fmtDateTime } from "../../lib/api";
import { getPlatformRole } from "../../lib/permissions";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";

export const ROUTE = "/admin/pilot-close-scorecard";
export const VIEWER_ROLES = ["super_admin", "platform_admin"];   // core/pilot_close_scorecard.py VIEWER_ROLES
const VERDICT = { not_ready: "Not ready", ready_for_founder_review: "Ready for founder review" };
export const ROW_STATUS = {
  not_met: "Not met",
  review: "Needs the founder's review",
  manual: "Not measured in the app",
  founder: "The founder's decision",
};
// Support ticket statuses (routes/admin_portal/support.py _SUPPORT_VALID_STATUSES) and the RF19 report's statuses
// (core/rf19_staging_uat_evidence_capture.py), in words. Anything else is shown with its underscores as spaces.
const TICKET_STATUS = { new: "New", in_progress: "In progress", waiting: "Waiting", resolved: "Resolved" };
const JOURNEY_STATUS = {
  ready: "Ready",
  blocked_pending_official_staging_evidence: "Blocked until official staging evidence is supplied",
  ready_for_founder_uat_review: "Ready for the founder's UAT review",
};
const words = (map, value) => map[value] || String(value ?? "").replace(/_/g, " ");
const BUCKETS = [["blocker", "Classified as blockers"], ["review", "For founder review"], ["non_blocking", "Classified non-blocking"]];
const CAPTION = "text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/75 font-medium";
const NOTE = "text-[14px] text-equinesync-graphite/80";

const identityKey = (user) =>
  JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id, user?.role, user?.platform_role]);

export default function AdminPilotScorecard() {
  const { user } = useAuth() || {};
  return VIEWER_ROLES.includes(getPlatformRole(user)) ? <Scorecard key={identityKey(user)} /> : null;
}

function Scorecard() {
  const [answer, setAnswer] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => setAnswer(null));
  useEffect(() => {
    const current = capture();
    Promise.resolve()
      .then(() => api.get(ROUTE, requestConfig))
      .then((response) => {
        const body = response?.data;
        if (current() && Array.isArray(body?.rows)) setAnswer({ body });
      })
      // Any failure shows nothing. Off is a 404, but the facility gate runs before the switch and can answer 403 while it
      // is off; only the two viewer roles ever ask, so a role refusal can't arrive; a privileged-session refusal is the
      // admin shell's. A section only for an answer adds nothing to Reports while the switch is off.
      .catch(() => {});
  }, [capture, requestConfig]);

  if (!answer) return null;
  return (
    <section className="mt-8 rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-6" data-testid="admin-pilot-scorecard">
      <div className={CAPTION}>Pilot-close scorecard</div>
      <Body body={answer.body} />
    </section>
  );
}

const nameOf = (rows, key) => rows.find((r) => r.key === key)?.criterion || key;
// The journeys row's evidence carries the RF19 report's status code (core/pilot_close_scorecard.py _journey_row,
// "... report status <code>"): it is shown in words, like the same status in the journeys list.
const evidenceOf = (row, journeys) => {
  const code = journeys.overall_status;
  if (row.key !== "rf19_journeys" || typeof row.evidence !== "string" || typeof code !== "string" || !code) return row.evidence;
  return row.evidence.split(`report status ${code}`).join(`report status: ${words(JOURNEY_STATUS, code)}`);
};

function Body({ body }) {
  const rows = body.rows;
  const findings = body.findings || {};
  const counts = findings.counts || {};
  const journeys = body.journeys || {};
  const notMet = Array.isArray(body.not_met) ? body.not_met : [];
  const checks = Array.isArray(body.founder_checks) ? body.founder_checks : [];
  return (
    <>
      <p className="mt-2 text-[14px] text-equinesync-graphite/80 max-w-3xl">
        Read-only: each close-of-pilot criterion and where its evidence comes from. Read {fmtDateTime(body.generated_at)}.
      </p>
      <p className="mt-4 text-[15px] text-equinesync-graphite" data-testid="admin-pilot-scorecard-verdict">
        Verdict: <span className="font-medium">{VERDICT[body.verdict] || body.verdict}</span>
      </p>
      {body.verdict === "ready_for_founder_review" && (
        <p className={`mt-1 ${NOTE}`}>This is not a pilot close: the founder decides that, and the app doesn't record it.</p>
      )}
      {notMet.length > 0 && (
        <p className={`mt-1 ${NOTE}`} data-testid="admin-pilot-scorecard-not-met">Not met: {notMet.map((k) => nameOf(rows, k)).join("; ")}.</p>
      )}
      {checks.length > 0 && (
        <p className={`mt-1 ${NOTE}`} data-testid="admin-pilot-scorecard-founder-checks">Checks the founder still makes: {checks.map((k) => nameOf(rows, k)).join("; ")}.</p>
      )}

      <ul className="mt-5 divide-y divide-equinesync-graphite/10 border-y border-equinesync-graphite/10">
        {rows.map((row) => (
          <li key={row.key} className="py-3" data-testid={`admin-pilot-scorecard-row-${row.key}`}>
            <div className="flex items-start justify-between gap-3 flex-wrap">
              <span className="text-[14px] text-equinesync-graphite font-medium">{row.criterion}</span>
              <span className="rounded-full border border-equinesync-graphite/25 px-2 py-0.5 text-[14px] text-equinesync-graphite"
                data-testid={`admin-pilot-scorecard-status-${row.key}`}>{ROW_STATUS[row.status] || row.status}</span>
            </div>
            <p className={`mt-1 ${NOTE}`} data-testid={`admin-pilot-scorecard-evidence-${row.key}`}>{evidenceOf(row, journeys)}</p>
            {Array.isArray(row.classes) && row.classes.length > 0 && (
              <details className="mt-1">
                <summary className={`${NOTE} cursor-pointer`}>The blocker classes ({row.classes.length})</summary>
                <ul className={`mt-1 list-disc pl-5 ${NOTE}`}>{row.classes.map((c) => <li key={c}>{c}</li>)}</ul>
              </details>
            )}
          </li>
        ))}
      </ul>

      <div className="mt-6">
        <div className={CAPTION}>Open in-app support tickets</div>
        <p className={`mt-1 ${NOTE}`}>
          Sorted by keyword, as a triage aid; a high or urgent ticket is never put under non-blocking. Reports made by
          email, phone or in person are not here.
        </p>
        <div className="mt-2 grid gap-2 sm:grid-cols-3">
          {/* core/pilot_close_scorecard.py _findings always counts all three buckets; a count is never stood in for. */}
          {BUCKETS.map(([key, label]) => (
            <div key={key} className="rounded-lg border border-equinesync-graphite/10 p-3">
              <div className="text-[14px] text-equinesync-graphite/80">{label}</div>
              <div className="font-display tabular-nums text-xl text-equinesync-graphite" data-testid={`admin-pilot-scorecard-count-${key}`}>
                {counts[key]}
              </div>
            </div>
          ))}
        </div>
        {findings.truncated === true && (
          <p className={`mt-2 ${NOTE}`} data-testid="admin-pilot-scorecard-truncated">Only the newest open tickets were read; older ones are not in these lists.</p>
        )}
        {BUCKETS.map(([key, label]) => (Array.isArray(findings[key]) && findings[key].length > 0 ? (
          <details key={key} className="mt-2" data-testid={`admin-pilot-scorecard-list-${key}`}>
            <summary className={`${NOTE} cursor-pointer`}>{label} ({findings[key].length})</summary>
            <ul className="mt-1 space-y-1">
              {findings[key].map((t) => (
                <li key={t.admin_ref} className={NOTE} data-testid={`admin-pilot-scorecard-ticket-${t.admin_ref}`}>
                  <span className="font-mono">{t.admin_ref}</span> · {t.subject || "No subject"}
                  {t.severity != null && ` · severity ${t.severity}`}{t.category ? ` · ${t.category}` : ""}{t.status ? ` · ${words(TICKET_STATUS, t.status)}` : ""}
                  {t.created_at ? ` · opened ${fmtDate(t.created_at)}` : ""}
                  {" · "}<Link className="underline" to={`/admin/portal/support?ticket=${encodeURIComponent(t.admin_ref)}`}>Open in Support</Link>
                </li>
              ))}
            </ul>
          </details>
        ) : null))}
      </div>

      <div className="mt-6" data-testid="admin-pilot-scorecard-journeys">
        <div className={CAPTION}>RF19 journeys</div>
        {journeys.available === true ? (
          <details className="mt-2">
            <summary className={`${NOTE} cursor-pointer`}>{journeys.ready} of {journeys.total} ready; report status: {words(JOURNEY_STATUS, journeys.overall_status)}</summary>
            <ul className="mt-1 space-y-1">
              {(journeys.rows || []).map((j) => (
                <li key={j.key} className={NOTE}>{j.area || j.key}: {words(JOURNEY_STATUS, j.status)}{j.blocker ? ` (${j.blocker})` : ""}</li>
              ))}
            </ul>
          </details>
        ) : (
          <p className={`mt-2 ${NOTE}`} data-testid="admin-pilot-scorecard-journeys-unread">
            Not read: the RF19 evidence report could not be read{journeys.reason ? ` (${journeys.reason})` : ""}.
          </p>
        )}
      </div>

      {[["non_blocking_classes", "Non-blocking by the close-of-pilot criteria"], ["not_pilot_close_blockers", "Not pilot-close blockers"]].map(([key, label]) => (
        Array.isArray(body[key]) && body[key].length > 0 ? (
          <details key={key} className="mt-3">
            <summary className={`${NOTE} cursor-pointer`}>{label} ({body[key].length})</summary>
            <ul className={`mt-1 list-disc pl-5 ${NOTE}`}>{body[key].map((c) => <li key={c}>{c}</li>)}</ul>
          </details>
        ) : null
      ))}
    </>
  );
}
