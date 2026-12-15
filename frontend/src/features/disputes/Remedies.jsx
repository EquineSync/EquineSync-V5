import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { CATEGORY_LABEL, timingLabel } from "../../lib/providerVisits";
import { AMOUNT, Block, ConfirmStep, FIELD, Links, Opener, TextStep, named } from "./DisputeFields";
import {
  MAX_REMEDIES, capital, liveRemedies, openerOf, remediesOf, remedyBlocked, remedyName, remedyRecord, remedyState,
} from "./disputeWords";

// FF-46-R010: the remedies on a service complaint (core/dispute_cases offer_remedy to close_complaint). The provider
// offers each one; whoever raised the complaint accepts or declines it, confirms it was done or says it was not, may
// release one that is still owed, and closes the complaint once nothing is offered or owed. The steps are sent by the
// case view's run(), which says what came of each, and the server re-checks every one.

const isRefund = (remedy) => remedy.method === "refund";
// A refund remedy is fulfilled only by linking its billing action (core fulfil_remedy), whose id no screen shows
// (disputeWords UNRECORDED), so it is never offered here. One offered another way is shown with what can be done.
const REFUND_UNRECORDED = "A refund can't be recorded on these screens yet: it needs a billing-action id that no screen shows.";

// A credit or refund the invoice can take no longer (disputeWords.remedyBlocked).
const blockedWords = (remedy, invoiceStatus) => (invoiceStatus === "void"
  ? `This invoice was voided, so a ${isRefund(remedy) ? "refund" : "credit"} on it can't be given.` : "This invoice can't take a refund as it stands.");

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
              {record?.note && <div className="whitespace-pre-wrap">The provider&apos;s record: {record.note}</div>}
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

// One remedy's steps, named for it, and by its place among the case's remedies: two can share a name.
function RemedyGroup({ row, remedy, children }) {
  const all = remediesOf(row);
  const place = all.length > 1 ? `, remedy ${all.findIndex((item) => item.id === remedy.id) + 1} of ${all.length}` : "";
  return (
    <div role="group" aria-label={`${remedyName(remedy)}${place}`} className="grid gap-2 border-l border-equine-hairline pl-3" data-testid={`dispute-remedy-steps-${remedy.id}`}>
      <p className="text-[12.5px] text-equine-ink break-words">{remedyName(remedy)}: {remedy.detail}</p>
      {children}
    </div>
  );
}

// lands: words shown in place of a button or a field, so focus can land on them (useFocusMoves).
const Muted = ({ children, testid, lands }) => <p className="text-[12.5px] text-equine-inkMuted" tabIndex={lands ? -1 : undefined} data-testid={testid}>{children}</p>;

function ClientRemedy({ row, remedy, invoiceStatus, busy, held, form, setForm, run, typed }) {
  const path = `remedies/${remedy.id}`;
  const t = (name) => `dispute-remedy-${name}-${remedy.id}`;
  const offered = remedy.state === "offered";
  const recorded = remedy.state === "awaiting_confirmation";
  const blocked = remedyBlocked(remedy, invoiceStatus);   // accepting and confirming it are refused
  const version = row.version;
  const text = { busy, held, onTyped: typed, onCancel: () => setForm(null) };
  return (
    <RemedyGroup row={row} remedy={remedy}>
      {blocked && <Muted testid={t("blocked")}>{blockedWords(remedy, invoiceStatus)} {offered ? "You can decline it." : recorded ? "You can release it, or say it was not done." : "You can release it."}</Muted>}
      {!blocked && isRefund(remedy) && <Muted testid={t("unrecorded")}>{REFUND_UNRECORDED} {offered ? "If you accept it, you can only release it here." : "You can release it."}</Muted>}
      {!blocked && recorded && <Muted>The provider recorded this as done. Confirm it only if it was. If it was not, it goes back to the provider.</Muted>}
      {!blocked && !offered && !recorded && !isRefund(remedy) && <Muted>The provider does this and records it here. If it is not going to be done, you can release it.</Muted>}
      <div className="flex flex-wrap gap-2">
        {offered && !blocked && (
          <ConfirmStep label="Accept" confirm="Yes, accept it" busy={busy} held={held} primary version={version} testid={t("accept")}
            question={remedy.kind === "apology" ? "Accept this apology? That settles this remedy." : "Accept this remedy? The provider then owes it to you."}
            onConfirm={() => run(`${path}/decision`, undefined, { decision: "accept" })} />
        )}
        {offered && form !== `decline:${remedy.id}` && <Opener label="Decline" opens={`decline:${remedy.id}`} setForm={setForm} busy={busy} testid={t("decline-open")} />}
        {recorded && !blocked && (
          <ConfirmStep label="Confirm it was done" question="Confirm this remedy was done?" confirm="Yes, confirm" busy={busy} held={held} primary version={version} testid={t("confirm")}
            onConfirm={() => run(`${path}/confirm`, undefined, { confirmed: true, ...named("fulfilled_at", remedy.fulfilled_at) })} />
        )}
        {recorded && form !== `undone:${remedy.id}` && <Opener label="It was not done" opens={`undone:${remedy.id}`} setForm={setForm} busy={busy} testid={t("undone-open")} />}
        {!offered && form !== `release:${remedy.id}` && <Opener label="Release it" opens={`release:${remedy.id}`} setForm={setForm} busy={busy} testid={t("release-open")} />}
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

// Closing a complaint keeps its claim on the invoice (core close_complaint); only withdrawing it frees the invoice.
const closeWords = (row) => [
  remediesOf(row).length ? "Close this complaint? It closes the case as resolved." : "No remedy has been offered yet. Close this complaint as resolved?",
  row.invoice_id ? "No other service complaint can be raised about this invoice after that." : null,
].filter(Boolean).join(" ");

// For whoever acts on the complaint's side. Remedies are decided only under review (core decide_remedy, confirm_remedy).
export function ClientRemedies({ row, invoiceStatus, ...steps }) {
  const live = liveRemedies(row);
  const t = (name) => `dispute-${name}-${row.id}`;
  if (row.status === "awaiting_information") {
    return live.length > 0 ? <Muted testid={t("remedies-wait")}>Answer the provider&apos;s question first. You can act on the remedies after that.</Muted> : null;
  }
  if (!["received", "under_review"].includes(row.status)) return null;
  return (
    <div className="grid gap-3">
      {live.map((remedy) => <ClientRemedy key={remedy.id} row={row} remedy={remedy} invoiceStatus={invoiceStatus} {...steps} />)}
      {live.length > 0
        ? <Muted testid={t("close-wait")}>You can close this complaint once every offered remedy is accepted or declined and nothing accepted is still owed.</Muted>
        : (
          <div>
            <ConfirmStep label="Close the complaint" confirm="Yes, close it" busy={steps.busy} held={steps.held} version={row.version} testid={t("close")}
              question={closeWords(row)}
              onConfirm={() => steps.run("close", undefined)} />
          </div>
        )}
    </div>
  );
}

// The provider's own visits (GET /service-provider/visits), which a rework is recorded with. They have their own switch
// and need the plan's visit capability (routes/provider_visits), so a refusal means a rework could be accepted here and
// never recorded: it is offered only once a read has answered (ready). The page's operating-center read already
// says whether the plan has visits (access.capability), and without it the list is not asked for: each refusal writes a
// denied audit row. Where the center could not say, the server is asked. `caseId` is the open case that needs the list
// (null: none), and each one opened reads it again. Held by the list of cases (ProviderDisputes), so a case's headline
// and its remedies go by one answer. `horseIds`: the horses shared with the provider now (null: not known).
const REFUSED = [401, 402, 403, 404];
export function useOwnVisits({ capture, requestConfig }, caseId, access) {
  const locked = Boolean(access.capability) && access.capability !== "granted";
  const wanted = !access.reading && !locked ? caseId : null;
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
  return { ...(locked ? { status: "refused", ready: false, items: [] } : visits), read, horseIds: access.horseIds || null };
}
// Whether a case has remedies whose steps may need the list: an open complaint about a horse.
export const needsVisits = (row) => row.kind === "service_complaint" && Boolean(row.horse_id) && ["received", "under_review"].includes(row.status);

// The visits that can settle this rework (core fulfil_remedy): for the complaint's horse, planned after it was
// accepted, not cancelled, and not already recorded for another remedy on this case. One used on another case is
// refused by the server.
const visitsFor = (row, remedy, items) => {
  const used = remediesOf(row).filter((other) => other.id !== remedy.id)
    .flatMap((other) => (other.links || []).filter((link) => link.verified).map((link) => link.id));
  return items.filter((visit) => (visit.horse_ids || []).includes(row.horse_id) && visit.status !== "cancelled"
    && Date.parse(visit.created_at) >= Date.parse(remedy.decided_at) && !used.includes(visit.id));
};
// A visit is planned only for a horse shared with the provider now (core provider_visits.plan).
const sharedNow = (row, visits) => !visits.horseIds || visits.horseIds.includes(row.horse_id);
// Whether this accepted rework can't be recorded here now, by the last list that was read: no visit in it fits, and
// none can be planned.
const noVisitFor = (row, remedy, visits) => visits.ready && !sharedNow(row, visits) && !visitsFor(row, remedy, visits.items).length;
// Whether none of a case's accepted reworks can be.
export const reworkStuck = (row, visits) => visits.status === "refused"
  || remediesOf(row).filter((remedy) => remedy.kind === "rework" && remedy.state === "accepted").every((remedy) => noVisitFor(row, remedy, visits));
const visitLabel = (visit) => `${visit.service || CATEGORY_LABEL[visit.category] || "Visit"}, ${timingLabel(visit.timing)}`;

const OFFER = {
  apology: { label: "Apology", detail: "Your apology, as they will read it", next: "Accepting it settles it." },
  rework: { label: "Rework", detail: "What you will do", next: "If it is accepted, plan a visit for this horse, and record it here with that visit once the work is done." },
  credit: { label: "Credit", detail: "What the credit is for", next: "If it is accepted, you give the credit yourself and record here how. Recording it does not change the invoice." },
};

function OfferForm({ kinds, client, notes, busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [wanted, setWanted] = useState("apology");
  const [detail, setDetail] = useState("");
  const [amount, setAmount] = useState("");
  const typed = Boolean(detail.trim() || amount.trim());
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const kind = wanted;
  const gone = !kinds.includes(kind);   // it was offered when it was chosen: what was typed for it is not sent as another kind
  const credit = kind === "credit";
  const amountOk = !credit || (AMOUNT.test(amount.trim()) && Number(amount) > 0);
  const ready = detail.trim() && amountOk && !gone && !busy && !held;
  const send = (event) => {
    event.preventDefault();
    if (!ready) return;
    onSubmit(credit ? { kind: "financial_correction", method: "credit", amount: Number(amount.trim()), detail: detail.trim() } : { kind, detail: detail.trim() });
  };
  return (
    <form className="grid gap-2 mt-2" onSubmit={send} data-testid={testid}>
      <label className="text-[12.5px] text-equine-inkMuted">Remedy
        <select className={FIELD} value={kind} disabled={busy} onChange={(event) => setWanted(event.target.value)} data-testid={`${testid}-kind`}>
          {[...kinds, ...(gone ? [kind] : [])].map((name) => <option key={name} value={name}>{OFFER[name].label}</option>)}
        </select>
      </label>
      {credit && (
        <label className="text-[12.5px] text-equine-inkMuted">Amount in dollars and cents, above 0, such as 75.50
          <input className={FIELD} inputMode="decimal" value={amount} disabled={busy} onChange={(event) => setAmount(event.target.value)} placeholder="0.00" data-testid={`${testid}-amount`} />
        </label>
      )}
      <label className="text-[12.5px] text-equine-inkMuted">{OFFER[kind].detail}
        <textarea className={FIELD} rows={3} maxLength={2000} value={detail} disabled={busy} onChange={(event) => setDetail(event.target.value)} data-testid={`${testid}-detail`} />
      </label>
      {gone ? <p className="text-[12.5px] text-equine-clay" data-testid={`${testid}-gone`}>{OFFER[kind].label} can&apos;t be offered now. Choose another remedy.</p>
        : <Muted>{capital(client)} accepts or declines this remedy. {OFFER[kind].next}</Muted>}
      {notes}
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Offer this remedy"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// aria-disabled, not disabled, while the read is out: a disabled button loses focus.
const ReadVisits = ({ visits, label, testid }) => {
  const reading = visits.status === "loading";
  return (
    <button type="button" className="underline" aria-disabled={reading} onClick={(event) => { if (!reading) visits.read(event); }} data-testid={testid}>
      {reading ? "Reading your visits..." : label}
    </button>
  );
};

const notRead = (visits) => (visits.status === "failed" ? `Your visits could not be read${visits.ready ? " again" : ""}. ` : "");
const NoVisit = ({ shared, client }) => (
  <>
    No visit can be used yet: it must be one you planned for this horse after the rework was accepted, not cancelled, and not used for another remedy.{" "}
    {shared ? <><Link className="underline" to="/service-provider/visits">Plan a visit</Link>, and record the rework here once it is done. </>
      : `This horse is not shared with you now, so a visit can't be planned for it. ${capital(client)} can release the rework. `}
  </>
);

function ReworkForm({ fit, visits, shared, client, busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [chosen, setChosen] = useState("");
  const [note, setNote] = useState(null);   // null: never typed in. Once it has been, its field stays, even emptied.
  const visit = fit.some((item) => item.id === chosen) ? chosen : "";
  const typed = Boolean(note?.trim() || visit);
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const ready = visit && !busy && !held;
  return (
    <form className="grid gap-2 mt-2" data-testid={testid}
      onSubmit={(event) => { event.preventDefault(); if (ready) onSubmit({ note: note?.trim() || null, links: [{ type: "provider_visit", id: visit }] }); }}>
      {fit.length > 0 && (
        <label className="text-[12.5px] text-equine-inkMuted">The visit for this rework
          <select className={FIELD} value={visit} disabled={busy} onChange={(event) => setChosen(event.target.value)} data-testid={`${testid}-visit`}>
            <option value="">Choose a visit</option>
            {fit.map((item) => <option key={item.id} value={item.id}>{visitLabel(item)}</option>)}
          </select>
        </label>
      )}
      <Muted testid={`${testid}-visits`} lands>
        {notRead(visits)}
        {fit.length > 0 && "Only visits you planned for this horse after the rework was accepted are listed. Record it once the work is done, not when the visit is planned. "}
        {visits.ready && !fit.length && <NoVisit shared={shared} client={client} />}
        <ReadVisits visits={visits} label="Read your visits again" testid={`${testid}-read`} />
      </Muted>
      {(fit.length > 0 || note !== null) && (
        <label className="text-[12.5px] text-equine-inkMuted">What was done (you can leave this blank)
          <textarea className={FIELD} rows={3} maxLength={2000} value={note || ""} disabled={busy} onChange={(event) => setNote(event.target.value)} data-testid={`${testid}-note`} />
        </label>
      )}
      <Muted>{capital(client)} confirms the rework was done, or says it was not and it comes back to you.</Muted>
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Record the rework"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function ProviderRemedy({ row, remedy, client, visits, sharedHorse, invoiceStatus, busy, held, form, setForm, run, typed }) {
  const t = (name) => `dispute-remedy-${name}-${remedy.id}`;
  const name = `record:${remedy.id}`;
  const record = (body) => run(`remedies/${remedy.id}/fulfil`, body);
  const shared = { busy, held, onTyped: typed, onCancel: () => setForm(null), testid: t("record") };
  const rework = remedy.kind === "rework";
  let step;
  if (remedy.state === "offered" && remedyBlocked(remedy, invoiceStatus)) step = <Muted testid={t("unrecorded")}>{blockedWords(remedy, invoiceStatus)} {capital(client)} can decline it.</Muted>;
  else if (remedy.state === "offered") step = <Muted>Waiting for {client} to accept or decline it.</Muted>;
  else if (remedyBlocked(remedy, invoiceStatus)) step = <Muted testid={t("unrecorded")}>{blockedWords(remedy, invoiceStatus)} {capital(client)} can release it.</Muted>;
  else if (remedy.state === "awaiting_confirmation") step = <Muted>You recorded this as done. {capital(client)} confirms it, or says it was not done and it comes back to you.</Muted>;
  else if (isRefund(remedy)) step = <Muted testid={t("unrecorded")}>{REFUND_UNRECORDED} {capital(client)} can release it.</Muted>;
  else if (rework && visits.status === "refused") step = <Muted testid={t("unrecorded")} lands>A rework is recorded with a visit you planned, and your visit list is not available, so it can&apos;t be recorded here now. {capital(client)} can release it.</Muted>;
  // No button then: the form behind it could not be sent. One already open stays, with what was typed and the same words.
  else if (form !== name && rework && noVisitFor(row, remedy, visits)) {
    step = (
      <Muted testid={t("unrecorded")} lands>
        {notRead(visits)}
        <NoVisit client={client} />
        <ReadVisits visits={visits} label="Read your visits again" testid={t("read")} />
      </Muted>
    );
  } else if (form !== name) step = <div><Opener label={rework ? "Record the rework" : "Record the credit"} opens={name} setForm={setForm} busy={busy} testid={t("record-open")} /></div>;
  else if (rework) step = <ReworkForm {...shared} fit={visitsFor(row, remedy, visits.items)} visits={visits} shared={sharedHorse} client={client} onSubmit={record} />;
  else {
    step = <TextStep {...shared} label="How the credit was given" maxLength={2000} button="Record the credit"
      hint={`${capital(client)} confirms the credit was given, or says it was not and it comes back to you.`} onSubmit={(note) => record({ note, links: [] })} />;
  }
  return <RemedyGroup row={row} remedy={remedy}>{step}</RemedyGroup>;
}

// For the provider who answers the complaint.
export function ProviderRemedies({ row, invoiceStatus, visits, ...steps }) {
  const { busy, held, form, setForm, run, typed } = steps;
  const open = ["received", "under_review"].includes(row.status);
  const sharedHorse = sharedNow(row, visits);
  const live = liveRemedies(row);
  const client = openerOf(row);
  const t = (name) => `dispute-${name}-${row.id}`;
  if (row.status === "awaiting_information") {
    return live.length > 0 ? <Muted testid={t("remedies-wait")}>Remedies wait until {client} answers your question.</Muted> : null;
  }
  if (!open) return null;
  const kinds = ["apology", ...(row.horse_id && visits.ready && sharedHorse ? ["rework"] : []), ...(row.invoice_id && invoiceStatus !== "void" ? ["credit"] : [])];
  const notes = (
    <>
      {row.horse_id && !sharedHorse && <Muted testid={t("offer-not-shared")}>Rework is not offered here: it is recorded with a visit you plan, and this horse is not shared with you now.</Muted>}
      {row.horse_id && sharedHorse && !visits.ready && (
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
      {live.map((remedy) => <ProviderRemedy key={remedy.id} row={row} remedy={remedy} client={client} visits={visits} sharedHorse={sharedHorse} invoiceStatus={invoiceStatus} {...steps} />)}
      {remediesOf(row).length >= MAX_REMEDIES ? <Muted testid={t("offer-full")}>This case has {MAX_REMEDIES} remedies, the most it can hold, so no more can be offered on it.</Muted>
        : form === "offer"
        ? <OfferForm kinds={kinds} client={client} notes={notes} busy={busy} held={held} onTyped={typed} testid={t("offer")}
            onSubmit={(body) => run("remedies", body)} onCancel={() => setForm(null)} />
        : <div><Opener label="Offer a remedy" opens="offer" setForm={setForm} busy={busy} testid={t("offer-open")} /></div>}
    </div>
  );
}
