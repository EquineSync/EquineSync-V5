/**
 * CareNotices — FF-21-R007: the barn's care reminders, help requests, escalations and status notices, as
 * GET /care/notice-configuration reports them (routes/care_notice_configuration.py, core/care_notice_configuration.py).
 * Read-only and always on; the server answers barn leads only (require_barn_lead), so the route and the Today link
 * are for leads, and a 403 says so plainly.
 *
 * The lead's ruling (B22): show what the response says and nothing more. A row's channels are what is set up, never
 * a promise of delivery; a row the response reports off says its channels are not in use. A field the response does
 * not give is not shown, so an empty or partial answer claims nothing.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { PageHeader } from "../components/Primitives";

const KIND_WORDS = {
  due_reminder: "Due reminder",
  help_request: "Help request",
  required_escalation: "Required escalation",
  status_notice: "Status notice",
};
const CHANNEL_WORDS = { inbox: "Inbox", email: "Email", sms: "SMS" };

const isRecord = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const isWords = (value) => typeof value === "string" && value.trim().length > 0;

function Line({ label, children, testid }) {
  return (
    <div className="flex flex-wrap gap-x-2 text-[13px]" data-testid={testid}>
      <dt className="text-equine-inkMuted">{label}:</dt>{" "}
      <dd className="text-equine-ink">{children}</dd>
    </div>
  );
}

function Status({ enabled, testid }) {
  if (enabled === true) return <Line label="Status" testid={testid}>On. The server reports it can run for this barn.</Line>;
  if (enabled === false) return <Line label="Status" testid={testid}>Off. The server reports it cannot run for this barn now.</Line>;
  return null;
}

function Channels({ channels, enabled, testid }) {
  if (!Array.isArray(channels)) return null;
  const named = channels.filter(isWords).map((c) => CHANNEL_WORDS[c] || c);
  if (!named.length) return <Line label="Channels set up" testid={testid}>None</Line>;
  // Set up is not delivered: only a row reported on has channels in use, and nothing here says a notice arrived.
  return (
    <Line label="Channels set up" testid={testid}>
      {named.join(", ")}{enabled === false ? ". Not in use while this is off." : ""}
    </Line>
  );
}

function Automatic({ automatic, testid }) {
  if (automatic === true) return <Line label="Automatic run" testid={testid}>On</Line>;
  if (automatic === false) return <Line label="Automatic run" testid={testid}>Off</Line>;
  if (automatic === null) return <Line label="Automatic run" testid={testid}>Not applicable</Line>;
  return null;
}

function Missing({ items, testid }) {
  if (!Array.isArray(items)) return null;
  const listed = items.filter(isWords);
  if (!listed.length) return <Line label="Missing configuration" testid={testid}>None listed</Line>;
  return (
    <div className="text-[13px]" data-testid={testid}>
      <dt className="text-equine-inkMuted">Missing configuration:</dt>{" "}
      <dd>
        <ul className="list-disc ml-5 text-equine-ink">
          {listed.map((item) => <li key={item}>{item}</li>)}
        </ul>
      </dd>
    </div>
  );
}

function NoticeRow({ row, index }) {
  const key = isWords(row.id) ? row.id : String(index);
  const testid = `care-notice-${key}`;
  return (
    <li className="rounded-xl border border-equine-hairline bg-equine-card p-4" data-testid={testid}>
      {isWords(row.label) && <h2 className="text-[15px] font-medium text-equine-ink mb-2">{row.label}</h2>}
      <dl className="space-y-1">
        <Status enabled={row.enabled} testid={`${testid}-status`} />
        {isWords(row.kind) && <Line label="Kind" testid={`${testid}-kind`}>{KIND_WORDS[row.kind] || row.kind}</Line>}
        {isWords(row.trigger) && <Line label="When" testid={`${testid}-trigger`}>{row.trigger}</Line>}
        {isWords(row.recipient) && <Line label="Recipients" testid={`${testid}-recipient`}>{row.recipient}</Line>}
        <Channels channels={row.channels} enabled={row.enabled} testid={`${testid}-channels`} />
        <Automatic automatic={row.automatic} testid={`${testid}-automatic`} />
        {isWords(row.controlled_by) && <Line label="Controlled by" testid={`${testid}-controlled-by`}>{row.controlled_by}</Line>}
        {isWords(row.quiet_hours) && <Line label="Quiet hours" testid={`${testid}-quiet-hours`}>{row.quiet_hours}</Line>}
        {isWords(row.acknowledgement) && <Line label="Acknowledgement" testid={`${testid}-acknowledgement`}>{row.acknowledgement}</Line>}
        {isWords(row.accountable_owner) && <Line label="Accountable owner" testid={`${testid}-owner`}>{row.accountable_owner}</Line>}
        <Missing items={row.missing_configuration} testid={`${testid}-missing`} />
      </dl>
    </li>
  );
}

function QuietHours({ quiet }) {
  if (!isRecord(quiet)) return null;
  // The time zone qualifies the window's times, so it is given only with a whole window.
  const hours = isWords(quiet.start) && isWords(quiet.end)
    ? `${quiet.start} to ${quiet.end}${isWords(quiet.timezone) ? ` (${quiet.timezone})` : ""}` : "";
  return (
    <>
      {quiet.enabled === true && <Line label="Barn quiet hours" testid="care-notices-quiet">On{hours ? `, ${hours}` : ""}</Line>}
      {quiet.enabled === false && <Line label="Barn quiet hours" testid="care-notices-quiet">Off</Line>}
      {isWords(quiet.applies_to) && <Line label="Quiet hours apply to" testid="care-notices-quiet-applies">{quiet.applies_to}</Line>}
    </>
  );
}

export function NoticeConfiguration({ data }) {
  if (!isRecord(data)) return null;
  const rows = Array.isArray(data.triggers) ? data.triggers.filter(isRecord) : null;
  return (
    <div className="space-y-5" data-testid="care-notices-configuration">
      <dl className="space-y-1">
        {data.sms_used === false && <Line label="SMS" testid="care-notices-sms">Not used by any notice listed here</Line>}
        {data.sms_used === true && <Line label="SMS" testid="care-notices-sms">Used by a notice listed here</Line>}
        <QuietHours quiet={data.quiet_hours} />
      </dl>
      {rows && rows.length === 0 && <p className="text-[13px] text-equine-ink" data-testid="care-notices-none">No notices are listed for this barn.</p>}
      {rows && rows.length > 0 && (
        <ul className="space-y-3" data-testid="care-notices-rows">
          {rows.map((row, index) => <NoticeRow key={isWords(row.id) ? row.id : index} row={row} index={index} />)}
        </ul>
      )}
    </div>
  );
}

export default function CareNotices() {
  const [read, setRead] = useState({ state: "loading", data: null });
  const reads = useRef(0);
  const scope = useOperationalContext(() => { reads.current += 1; setRead({ state: "locked", data: null }); });
  const { capture, requestConfig } = scope;

  const load = useCallback(async () => {
    const current = capture(); if (!current()) return;
    const mine = ++reads.current;
    setRead((previous) => ({ ...previous, state: previous.data ? "answered" : "loading" }));
    try {
      const { data } = await api.get("/care/notice-configuration", requestConfig);
      if (current() && mine === reads.current) setRead({ state: "answered", data });
    } catch (error) {
      if (!current() || mine !== reads.current) return;
      const status = error?.response?.status;
      setRead({ state: status === 401 ? "signedOut" : status === 403 ? "forbidden" : status === 404 ? "missing" : "failed",
        data: null });
    }
  }, [capture, requestConfig]);

  useEffect(() => { load(); return () => { reads.current += 1; }; }, [load]);

  return (
    <div className="max-w-4xl mx-auto pb-16" data-testid="care-notices-page">
      <PageHeader eyebrow="Care" title="Care notices"
        subtitle="How care reminders, help requests, escalations and status notices are set up for this barn, as the server reports them. Nothing here can be changed." />
      {read.state === "loading" && <p role="status" className="text-[13px] text-equine-inkMuted">Loading…</p>}
      {read.state === "forbidden" && <p role="alert" className="text-[14px] text-equine-ink" data-testid="care-notices-forbidden">You don't have access.</p>}
      {read.state === "signedOut" && <p role="alert" className="text-[14px] text-equine-ink" data-testid="care-notices-signed-out">Sign in again to see this.</p>}
      {read.state === "missing" && <p role="alert" className="text-[14px] text-equine-ink" data-testid="care-notices-missing">This isn't available here.</p>}
      {read.state === "locked" && <p role="alert" className="text-[14px] text-equine-ink" data-testid="care-notices-locked">Your sign-in or active barn changed. Reload this page to see the set-up for the barn you are in now.</p>}
      {read.state === "failed" && (
        <p role="alert" className="text-[14px] text-equine-ink" data-testid="care-notices-failed">
          The care notice set-up could not be loaded.{" "}
          <button type="button" className="underline" onClick={load} data-testid="care-notices-retry">Try again</button>
        </p>
      )}
      {read.state === "answered" && <NoticeConfiguration data={read.data} />}
    </div>
  );
}
