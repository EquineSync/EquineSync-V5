import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { CATEGORY_LABEL, timingLabel } from "../../lib/providerVisits";
import { AMOUNT, Block, ConfirmStep, FIELD, Links, Opener, TextStep, named } from "./DisputeFields";
import { capital, liveRemedies, openerOf, remediesOf, remedyName, remedyRecord, remedyState } from "./disputeWords";

// FF-46-R010: the remedies on a service complaint (core/dispute_cases offer_remedy to close_complaint). The provider
// offers each one; whoever raised the complaint accepts or declines it, confirms it was done or says it was not, may
// release one that is still owed, and closes the complaint once nothing is offered or owed. The steps are sent by the
// case view's run(), which says what came of each, and the server re-checks every one.

const isRefund = (remedy) => remedy.method === "refund";
// A refund remedy is fulfilled only by linking its billing action (core fulfil_remedy), whose id no screen shows
// (disputeWords UNRECORDED), so it is never offered here. One offered another way is shown with what can be done.
const REFUND_UNRECORDED = "A refund can't be recorded on these screens yet: it needs a billing-action id that no screen shows.";

const REASON = { declined: "Why it was declined", released: "Why it was released" };

export function RemedyList({ row }) {
  const remedies = remediesOf(row);
  if (!remedies.length) return null;
  return (
    <Block title="Remedies" testid={`dispute-remedies-${row.id}`}>
      <ul className="space-y-2 text-[12.5px] text-equine-ink">
        {remedies.map((remedy) => {
          const record = remedyRecord(remedy);
          return (
            <li key={remedy.id} className="break-words" data-testid={`dispute-remedy-${remedy.id}`}>
              <div>{remedyName(remedy)}: {remedyState(remedy)}</div>
              <div className="whitespace-pre-wrap text-equine-inkMuted">{remedy.detail}</div>
              {record?.note && <div className="whitespace-pre-wrap">What was done: {record.note}</div>}
              {record && <Links links={record.links} />}
              {remedy.reason && <div className="text-equine-inkMuted">{REASON[remedy.state] || "Reason"}: {remedy.reason}</div>}
              {(remedy.history || []).map((round, index) => (
                <div key={index} className="text-equine-inkMuted">An earlier record{round.note ? ` (${round.note})` : ""} was said not done: {round.reason}</div>
              ))}
            </li>
          );
        })}
      </ul>
    </Block>
  );
}

// One remedy's steps, named for it: several can be open on a case at once.
function RemedyGroup({ remedy, children }) {
  return (
    <div role="group" aria-label={remedyName(remedy)} className="grid gap-2 border-l border-equine-hairline pl-3" data-testid={`dispute-remedy-steps-${remedy.id}`}>
      <p className="text-[12.5px] text-equine-ink break-words">{remedyName(remedy)}: {remedy.detail}</p>
      {children}
    </div>
  );
}

const Muted = ({ children, testid }) => <p className="text-[12.5px] text-equine-inkMuted" data-testid={testid}>{children}</p>;

function ClientRemedy({ remedy, version, busy, held, form, setForm, run, typed }) {
  const path = `remedies/${remedy.id}`;
  const t = (name) => `dispute-remedy-${name}-${remedy.id}`;
  const offered = remedy.state === "offered";
  const recorded = remedy.state === "awaiting_confirmation";
  const text = { busy, held, onTyped: typed, onCancel: () => setForm(null) };
  return (
    <RemedyGroup remedy={remedy}>
      {isRefund(remedy) && <Muted testid={t("unrecorded")}>{REFUND_UNRECORDED} {offered ? "If you accept it, you can only release it here." : "You can release it."}</Muted>}
      {recorded && <Muted>The provider recorded this as done. Confirm it only if it was. If it was not, it goes back to the provider.</Muted>}
      {!offered && !recorded && !isRefund(remedy) && <Muted>The provider does this and records it here. If it is not going to be done, you can release it.</Muted>}
      <div className="flex flex-wrap gap-2">
        {offered && (
          <ConfirmStep label="Accept" confirm="Yes, accept it" busy={busy} held={held} primary version={version} testid={t("accept")}
            question={remedy.kind === "apology" ? "Accept this apology? That settles this remedy." : "Accept this remedy? The provider then owes it to you."}
            onConfirm={() => run(`${path}/decision`, undefined, { decision: "accept" })} />
        )}
        {offered && form !== `decline:${remedy.id}` && <Opener label="Decline" busy={busy} onClick={() => setForm(`decline:${remedy.id}`)} testid={t("decline-open")} />}
        {recorded && (
          <ConfirmStep label="Confirm it was done" question="Confirm this remedy was done?" confirm="Yes, confirm" busy={busy} held={held} primary version={version} testid={t("confirm")}
            onConfirm={() => run(`${path}/confirm`, undefined, { confirmed: true, ...named("fulfilled_at", remedy.fulfilled_at) })} />
        )}
        {recorded && form !== `undone:${remedy.id}` && <Opener label="It was not done" busy={busy} onClick={() => setForm(`undone:${remedy.id}`)} testid={t("undone-open")} />}
        {!offered && form !== `release:${remedy.id}` && <Opener label="Release it" busy={busy} onClick={() => setForm(`release:${remedy.id}`)} testid={t("release-open")} />}
      </div>
      {offered && form === `decline:${remedy.id}` && (
        <TextStep {...text} optional label="Why you are declining it (you can leave this blank)" maxLength={1000} button="Decline it" testid={t("decline")}
          onSubmit={(reason) => run(`${path}/decision`, { decision: "decline", reason: reason || null })} />
      )}
      {recorded && form === `undone:${remedy.id}` && (
        <TextStep {...text} label="What was not done" maxLength={1000} button="Send" testid={t("undone")}
          onSubmit={(reason) => run(`${path}/confirm`, { confirmed: false, reason }, named("fulfilled_at", remedy.fulfilled_at))} />
      )}
      {!offered && form === `release:${remedy.id}` && (
        <TextStep {...text} label="Why you are releasing it" maxLength={1000} button="Release it" testid={t("release")}
          hint="The provider then no longer owes this remedy. The case keeps your reason."
          onSubmit={(reason) => run(`${path}/decision`, { decision: "release", reason }, { fulfilled_at: remedy.fulfilled_at || null })} />
      )}
    </RemedyGroup>
  );
}

// For whoever raised the complaint. Remedies are decided only under review (core decide_remedy, confirm_remedy).
export function ClientRemedies({ row, ...steps }) {
  const live = liveRemedies(row);
  const t = (name) => `dispute-${name}-${row.id}`;
  if (row.status === "awaiting_information") {
    return live.length > 0 ? <Muted testid={t("remedies-wait")}>Answer the provider&apos;s question first. You can act on the remedies after that.</Muted> : null;
  }
  if (!["received", "under_review"].includes(row.status)) return null;
  return (
    <div className="grid gap-3">
      {live.map((remedy) => <ClientRemedy key={remedy.id} remedy={remedy} version={row.version} {...steps} />)}
      {live.length > 0
        ? <Muted testid={t("close-wait")}>You can close this complaint once every offered remedy is accepted or declined and nothing accepted is still owed.</Muted>
        : (
          <div>
            <ConfirmStep label="Close the complaint" confirm="Yes, close it" busy={steps.busy} held={steps.held} version={row.version} testid={t("close")}
              question={remediesOf(row).length ? "Close this complaint? It closes the case as resolved." : "No remedy has been offered yet. Close this complaint as resolved?"}
              onConfirm={() => steps.run("close", undefined)} />
          </div>
        )}
    </div>
  );
}

// The provider's own visits (GET /service-provider/visits), which a rework is recorded with. They have their own switch
// and need the plan's visit capability (routes/provider_visits), so a refusal means a rework could be accepted here and
// never recorded: it is offered only once this read has answered (ready).
const REFUSED = [401, 402, 403, 404];
function useOwnVisits({ capture, requestConfig }, wanted) {
  const [visits, setVisits] = useState({ status: "loading", ready: false, items: [] });
  const latest = useRef(0);
  const read = useCallback(async () => {
    const current = capture();
    latest.current += 1;
    const sent = latest.current;
    const stands = () => current() && sent === latest.current;
    setVisits((was) => ({ ...was, status: "loading" }));
    try {
      const { data } = await api.get("/service-provider/visits", requestConfig);
      if (!stands()) return;
      if (!Array.isArray(data?.items)) throw new Error("Unexpected answer");
      setVisits({ status: "read", ready: true, items: data.items });
    } catch (error) {
      if (!stands()) return;
      setVisits((was) => (REFUSED.includes(error?.response?.status) ? { status: "refused", ready: false, items: [] } : { ...was, status: "failed" }));
    }
  }, [capture, requestConfig]);
  useEffect(() => { if (wanted) read(); }, [wanted, read]);
  return { ...visits, read };
}

// The visits that can settle this rework (core fulfil_remedy): for the complaint's horse, planned after it was
// accepted, not cancelled, and not already recorded for another remedy on this case. One used on another case is
// refused by the server.
const visitsFor = (row, remedy, items) => {
  const used = remediesOf(row).filter((other) => other.id !== remedy.id)
    .flatMap((other) => (other.links || []).filter((link) => link.verified).map((link) => link.id));
  return items.filter((visit) => (visit.horse_ids || []).includes(row.horse_id) && visit.status !== "cancelled"
    && Date.parse(visit.created_at) >= Date.parse(remedy.decided_at) && !used.includes(visit.id));
};
const visitLabel = (visit) => `${visit.service || CATEGORY_LABEL[visit.category] || "Visit"}, ${timingLabel(visit.timing)}`;

const OFFER = {
  apology: { label: "Apology", detail: "Your apology, as they will read it", next: "Accepting it settles it." },
  rework: { label: "Rework", detail: "What you will do", next: "If it is accepted, plan a visit for this horse, then record it here with that visit." },
  credit: { label: "Credit", detail: "What the credit is for", next: "If it is accepted, you give the credit yourself and record here how. Recording it does not change the invoice." },
};

function OfferForm({ kinds, client, notes, busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [wanted, setWanted] = useState("apology");
  const [detail, setDetail] = useState("");
  const [amount, setAmount] = useState("");
  const typed = Boolean(detail.trim() || amount.trim());
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const kind = kinds.includes(wanted) ? wanted : "apology";
  const credit = kind === "credit";
  const amountOk = !credit || (AMOUNT.test(amount.trim()) && Number(amount) > 0);
  const ready = detail.trim() && amountOk && !busy && !held;
  const send = (event) => {
    event.preventDefault();
    if (!ready) return;
    onSubmit(credit ? { kind: "financial_correction", method: "credit", amount: Number(amount.trim()), detail: detail.trim() } : { kind, detail: detail.trim() });
  };
  return (
    <form className="grid gap-2 mt-2" onSubmit={send} data-testid={testid}>
      <label className="text-[12.5px] text-equine-inkMuted">Remedy
        <select className={FIELD} value={kind} disabled={busy} onChange={(event) => setWanted(event.target.value)} data-testid={`${testid}-kind`}>
          {kinds.map((name) => <option key={name} value={name}>{OFFER[name].label}</option>)}
        </select>
      </label>
      {credit && (
        <label className="text-[12.5px] text-equine-inkMuted">Amount in dollars
          <input className={FIELD} inputMode="decimal" value={amount} disabled={busy} onChange={(event) => setAmount(event.target.value)} placeholder="0.00" data-testid={`${testid}-amount`} />
        </label>
      )}
      <label className="text-[12.5px] text-equine-inkMuted">{OFFER[kind].detail}
        <textarea className={FIELD} rows={3} maxLength={2000} value={detail} disabled={busy} onChange={(event) => setDetail(event.target.value)} data-testid={`${testid}-detail`} />
      </label>
      <Muted>{capital(client)} accepts or declines this remedy. {OFFER[kind].next}</Muted>
      {notes}
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Offer this remedy"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

const ReadVisits = ({ visits, label, testid }) => (
  <button type="button" className="underline" disabled={visits.status === "loading"} onClick={visits.read} data-testid={testid}>
    {visits.status === "loading" ? "Reading your visits..." : label}
  </button>
);

function ReworkForm({ fit, visits, client, busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [chosen, setChosen] = useState("");
  const [note, setNote] = useState("");
  const visit = fit.some((item) => item.id === chosen) ? chosen : "";
  const typed = Boolean(note.trim() || visit);
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const ready = visit && !busy && !held;
  return (
    <form className="grid gap-2 mt-2" data-testid={testid}
      onSubmit={(event) => { event.preventDefault(); if (ready) onSubmit({ note: note.trim() || null, links: [{ type: "provider_visit", id: visit }] }); }}>
      {fit.length > 0 && (
        <label className="text-[12.5px] text-equine-inkMuted">The visit for this rework
          <select className={FIELD} value={visit} disabled={busy} onChange={(event) => setChosen(event.target.value)} data-testid={`${testid}-visit`}>
            <option value="">Choose a visit</option>
            {fit.map((item) => <option key={item.id} value={item.id}>{visitLabel(item)}</option>)}
          </select>
        </label>
      )}
      <Muted testid={`${testid}-visits`}>
        {visits.status === "failed" ? "Your visits could not be read. " : fit.length ? "Only visits you planned for this horse after the rework was accepted are listed. "
          : "No visit planned for this horse since the rework was accepted. "}
        {visits.status !== "failed" && <><Link className="underline" to="/service-provider/visits">Plan a visit</Link>, then come back here. </>}
        <ReadVisits visits={visits} label="Read your visits again" testid={`${testid}-read`} />
      </Muted>
      <label className="text-[12.5px] text-equine-inkMuted">What was done (you can leave this blank)
        <textarea className={FIELD} rows={3} maxLength={2000} value={note} disabled={busy} onChange={(event) => setNote(event.target.value)} data-testid={`${testid}-note`} />
      </label>
      <Muted>{capital(client)} confirms the rework was done, or says it was not and it comes back to you.</Muted>
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Record the rework"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function ProviderRemedy({ row, remedy, client, visits, invoiceStatus, busy, held, form, setForm, run, typed }) {
  const t = (name) => `dispute-remedy-${name}-${remedy.id}`;
  const name = `record:${remedy.id}`;
  const record = (body) => run(`remedies/${remedy.id}/fulfil`, body);
  const shared = { busy, held, onTyped: typed, onCancel: () => setForm(null), testid: t("record") };
  const rework = remedy.kind === "rework";
  let step;
  if (remedy.state === "offered") step = <Muted>Waiting for {client} to accept or decline it.</Muted>;
  else if (remedy.state === "awaiting_confirmation") step = <Muted>You recorded this as done. {capital(client)} confirms it, or says it was not done and it comes back to you.</Muted>;
  else if (isRefund(remedy)) step = <Muted testid={t("unrecorded")}>{REFUND_UNRECORDED} {capital(client)} can release it.</Muted>;
  else if (rework && visits.status === "refused") step = <Muted testid={t("unrecorded")}>A rework is recorded with a visit you planned, and your visit list is not available, so it can&apos;t be recorded here now. {capital(client)} can release it.</Muted>;
  else if (!rework && invoiceStatus === "void") step = <Muted testid={t("unrecorded")}>This invoice was voided, so a credit on it can&apos;t be given. {capital(client)} can release it.</Muted>;
  else if (form !== name) step = <div><Opener label={rework ? "Record the rework" : "Record the credit"} busy={busy} onClick={() => setForm(name)} testid={t("record-open")} /></div>;
  else if (rework) step = <ReworkForm {...shared} fit={visitsFor(row, remedy, visits.items)} visits={visits} client={client} onSubmit={record} />;
  else {
    step = <TextStep {...shared} label="How the credit was given" maxLength={2000} button="Record the credit"
      hint={`${capital(client)} confirms the credit was given, or says it was not and it comes back to you.`} onSubmit={(note) => record({ note, links: [] })} />;
  }
  return <RemedyGroup remedy={remedy}>{step}</RemedyGroup>;
}

// For the provider who answers the complaint.
export function ProviderRemedies({ row, disputes, invoiceStatus, ...steps }) {
  const { busy, held, form, setForm, run, typed } = steps;
  const open = ["received", "under_review"].includes(row.status);
  const visits = useOwnVisits(disputes, open && Boolean(row.horse_id));
  const live = liveRemedies(row);
  const client = openerOf(row);
  const t = (name) => `dispute-${name}-${row.id}`;
  if (row.status === "awaiting_information") {
    return live.length > 0 ? <Muted testid={t("remedies-wait")}>Remedies wait until {client} answers your question.</Muted> : null;
  }
  if (!open) return null;
  const kinds = ["apology", ...(row.horse_id && visits.ready ? ["rework"] : []), ...(row.invoice_id && invoiceStatus !== "void" ? ["credit"] : [])];
  const notes = (
    <>
      {row.horse_id && !visits.ready && (
        <Muted testid={t("offer-no-rework")}>
          {visits.status === "refused" ? "Rework is not offered here: it is recorded with a visit you planned, and your visit list is not available."
            : <>Rework is offered once your visits can be read. <ReadVisits visits={visits} label="Try again" testid={t("offer-read-visits")} /></>}
        </Muted>
      )}
      {row.invoice_id && invoiceStatus !== "void" && <Muted>A refund is not offered here: recording it needs its billing-action id, which no screen shows yet.</Muted>}
      {row.invoice_id && invoiceStatus === "void" && <Muted>This invoice was voided, so a credit on it is not offered.</Muted>}
    </>
  );
  return (
    <div className="grid gap-3">
      <Muted testid={t("complaint")}>A service complaint is settled by remedies, each accepted separately. {capital(client)} closes it once nothing accepted is still owed.</Muted>
      {live.map((remedy) => <ProviderRemedy key={remedy.id} row={row} remedy={remedy} client={client} visits={visits} invoiceStatus={invoiceStatus} {...steps} />)}
      {form === "offer"
        ? <OfferForm kinds={kinds} client={client} notes={notes} busy={busy} held={held} onTyped={typed} testid={t("offer")}
            onSubmit={(body) => run("remedies", body)} onCancel={() => setForm(null)} />
        : <div><Opener label="Offer a remedy" busy={busy} onClick={() => setForm("offer")} testid={t("offer-open")} /></div>}
    </div>
  );
}
