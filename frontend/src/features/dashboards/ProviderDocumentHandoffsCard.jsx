import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { Card } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { PURPOSE_LABEL } from "../../components/DocumentHandoffsReceived";
import useProviderRecipients, { nameable, personLabel } from "./useProviderRecipients";
import { newRequestId } from "../../lib/recordWrites";

// FF-26-R006, the provider's side: hand chosen documents on a shared horse to named people, with what they are for
// (routes/provider_documents.py, core/provider_document_handoffs.py). Making a handoff needs the document uploads
// capability; listing and withdrawing need only a provider account, because recipients keep reading a handoff after
// the account stops granting uploads. So the card reads its list for every provider, once, and nothing else until
// something is chosen. Without the capability it draws no form and asks for nothing the form uses (a refused
// capability is recorded): with no handoffs it draws nothing, with some it lists them with Withdraw. A handoff on a
// horse the provider no longer has access to stays listed, from what it stored, with Withdraw too. Nothing shows
// until the server answers: where the switch is off it answers 404, and a first read that fails for another reason
// cannot tell, so it shows nothing. A horse's documents are read when it is chosen. Recipients come from the people
// provider messaging lists for the horse, which needs the messaging capability.
const HANDOFFS = "/service-provider/document-handoffs";
const DOCUMENTS = "/service-provider/documents";
const MAX = 10;
const GONE = new Set([401, 403, 404]);
const LOST = "No answer came back, so your handoffs have been read again. Check whether this was saved before saving again.";
const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
// What can be handed off, as far as the list says: uploaded, not archived, not an invoice attachment. A document this
// dashboard uploaded is kept in protected recovery storage and is handed off like one kept in object storage. The list
// does not say where a file is kept, so a row with no stored file at all (nothing writes one today) would be offered
// here and then refused by the server, in its own words.
const handable = (doc) => doc?.status === "uploaded" && !doc.archived_at && doc.kind !== "invoice_attachment";
// How many documents a row handed off and, for an active row, how many of them can no longer be opened. The server
// counts the documents whose own conditions still hold (openable_documents: uploaded, not archived, not an invoice
// attachment, a stored file recorded). It does not count whether the horse is still at the handoff's barn, whether
// each recipient is still connected to it, or whether the file's bytes are still there, so the row says only
// what is true whoever reads: how many cannot be opened, never how many can. A withdrawn row, or an answer with no count, says neither.
// A row on a horse the provider no longer has access to (access_ended) carries no document ids, only how many the
// handoff named when it was made, and nothing read now: it says that number, as handed off.
const ended = (row) => row.access_ended === true;
const documentWords = (row) => {
  if (ended(row)) {
    const named = Number.isInteger(row.document_count) ? row.document_count : 0;
    return `${named === 1 ? "1 document" : `${named} documents`} handed off`;
  }
  const count = (row.document_ids || []).length;
  const words = count === 1 ? "1 document" : `${count} documents`;
  const closed = row.status === "active" && Number.isInteger(row.openable_documents) ? count - row.openable_documents : 0;
  if (closed <= 0) return words;
  if (count === 1) return `${words} (it can no longer be opened)`;
  return closed >= count ? `${words} (none can be opened now)` : `${words} (${closed} can no longer be opened)`;
};

export default function ProviderDocumentHandoffsCard({ granted, messagingGranted, horses }) {
  return <Handoffs granted={Boolean(granted)} messagingGranted={Boolean(granted && messagingGranted)} horses={horses || []} />;
}

function Handoffs({ granted, messagingGranted, horses }) {
  const [handoffs, setHandoffs] = useState(null);
  const [stale, setStale] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setHandoffs(null); setStale(false); });
  const latest = useRef(0);
  const load = useCallback(async () => {
    const mine = ++latest.current;
    const current = capture();
    try {
      const { data } = await api.get(HANDOFFS, requestConfig);
      if (!current() || mine !== latest.current) return;
      if (!Array.isArray(data?.items)) { setStale(true); return; }
      setHandoffs(data.items); setStale(false);
    } catch (err) {
      if (!current() || mine !== latest.current) return;
      if (GONE.has(err?.response?.status)) setHandoffs(null); else setStale(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const recipients = useProviderRecipients(messagingGranted, capture, requestConfig);
  const scope = { capture, requestConfig };
  const replace = (row) => setHandoffs((now) => (now || []).map((item) => (item.id === row.id ? row : item)));

  if (handoffs === null) return null;
  // An account that cannot make a handoff and has made none has nothing here.
  if (!granted && handoffs.length === 0) return null;
  const anyActive = handoffs.some((row) => row.status === "active");
  return (
    <Card hover={false} className="mb-10" data-testid="provider-document-handoffs">
      <h2 className="font-display text-2xl text-equine-ink">{granted ? "Hand documents to someone" : "Your handoffs"}</h2>
      {granted ? null : (
        <p className="text-sm text-equine-ink mt-1" data-testid="provider-document-handoffs-closed">
          You can't hand off more documents on this account right now.{anyActive ? " You can still withdraw the active ones below." : ""}
        </p>
      )}
      <p className="text-sm text-equine-inkMuted mt-1">
        {granted
          ? "Choose some of your uploaded documents on a shared horse, say what they are for, and name who receives them: "
            + "the horse's owner, its trainer or its barn's admin and managers. They"
          : "The people you handed documents to"}{" "}
        can open a document only while you keep the handoff, you have not archived the document, the horse is still at
        the barn it was at when you made the handoff, and they are still{" "}
        {granted ? "one of those people" : "the horse's owner, its trainer or an admin or manager of its barn"}.
        Nobody is notified. If your access to a horse ends, its handoffs stay in this list so you can still withdraw
        them; until you do, their recipients keep them.
      </p>
      {stale ? (
        <p role="status" className="text-sm text-equine-inkMuted mt-2" data-testid="provider-document-handoffs-stale">
          This may be out of date: it could not be read again.
        </p>
      ) : null}
      {granted ? (
        <>
          <HandoffForm scope={scope} horses={horses} messagingGranted={messagingGranted}
            recipients={recipients} onCreated={(row) => setHandoffs((now) => [row, ...(now || [])])} onLost={load} />
          <h3 className="text-equine-ink text-[15px] mt-6">Your handoffs</h3>
        </>
      ) : null}
      {handoffs.length === 0 ? (
        <p className="text-sm text-equine-inkMuted mt-1" data-testid="provider-document-handoffs-none">No documents handed off yet.</p>
      ) : (
        <ul className="mt-2 grid gap-3">
          {handoffs.map((row) => (
            <HandoffRow key={row.id} row={row} scope={scope} onChanged={replace} onLost={load} />
          ))}
        </ul>
      )}
    </Card>
  );
}

function HandoffRow({ row, scope, onChanged, onLost }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const active = row.status === "active";
  const people = ended(row) ? (Number.isInteger(row.recipient_count) ? row.recipient_count : 0)
    : (row.recipient_user_ids || []).length;
  const withdraw = async () => {
    if (busy) return;
    const current = scope.capture();
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(`${HANDOFFS}/${encodeURIComponent(row.id)}/withdraw`, {}, scope.requestConfig);
      if (!current()) return;
      setAsking(false);
      if (data?.id === row.id) onChanged(data); else onLost();
    } catch (err) {
      if (!current()) return;
      if (!err?.response) { setError("No answer came back, so your handoffs have been read again."); onLost(); }
      else setError(detailText(err, "The handoff could not be withdrawn. Try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };
  return (
    <li className="rounded-lg border border-equine-hairline p-3" data-testid={`provider-document-handoff-${row.id}`}>
      <div className="text-equine-ink">
        {row.horse_name || "A horse"} · {PURPOSE_LABEL[row.purpose] || "Documents"}{row.purpose_note ? `: ${row.purpose_note}` : ""}
      </div>
      <div className="text-sm text-equine-inkMuted">
        {documentWords(row)} · to {people === 1 ? "1 person" : `${people} people`} ·{" "}
        {fmtDate(row.created_at)} ·{" "}
        <span data-testid={`provider-document-handoff-status-${row.id}`}>
          {active ? (ended(row) ? "Active · your access to this horse has ended" : "Active")
            : `Withdrawn${row.withdrawn_at ? ` ${fmtDate(row.withdrawn_at)}` : ""}`}
        </span>
      </div>
      {active && !asking ? (
        <button type="button" className="btn-secondary text-sm mt-2" onClick={() => setAsking(true)}
          data-testid={`provider-document-handoff-withdraw-${row.id}`}>Withdraw</button>
      ) : null}
      {active && asking ? (
        <div className="mt-2 grid gap-2" data-testid={`provider-document-handoff-confirm-${row.id}`}>
          <p className="text-sm text-equine-ink">
            Withdraw this handoff? Its recipients will no longer see it or open its documents here, and it cannot be undone.
          </p>
          <div className="flex gap-2">
            <button type="button" className="btn-primary text-sm" disabled={busy} onClick={withdraw}
              data-testid={`provider-document-handoff-withdraw-yes-${row.id}`}>{busy ? "Withdrawing…" : "Withdraw"}</button>
            <button type="button" className="btn-secondary text-sm" disabled={busy} onClick={() => setAsking(false)}>Keep it</button>
          </div>
        </div>
      ) : null}
      {error ? <p role="alert" className="text-sm text-equine-ink mt-1" data-testid={`provider-document-handoff-error-${row.id}`}>{error}</p> : null}
    </li>
  );
}

function HandoffForm({ scope, horses, messagingGranted, recipients, onCreated, onLost }) {
  const [horseId, setHorseId] = useState("");
  const [onHorse, setOnHorse] = useState(null);   // the chosen horse's documents: null, "loading", "failed" or a list
  const docsRead = useRef(0);
  const [chosen, setChosen] = useState([]);
  const [purpose, setPurpose] = useState("");
  const [note, setNote] = useState("");
  const [to, setTo] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // One request id per form contents: the same choices sent again (after an answer was lost, say) carry the same id,
  // so the server answers from the handoff it stored and tells nobody twice. Any change, or a saved handoff, starts a
  // new one.
  const attempt = useRef(null);
  const readDocuments = async (id) => {
    const mine = ++docsRead.current;
    if (!id) { setOnHorse(null); return; }
    const current = scope.capture();
    setOnHorse("loading");
    try {
      const { data } = await api.get(DOCUMENTS, { ...scope.requestConfig, params: { horse_id: id } });
      if (current() && mine === docsRead.current) {
        setOnHorse(Array.isArray(data?.items) ? data.items.filter((doc) => doc.horse_id === id && handable(doc)) : "failed");
      }
    } catch {
      if (current() && mine === docsRead.current) setOnHorse("failed");
    }
  };
  const people = recipients.byHorse[horseId];
  const choices = Array.isArray(people) ? people.filter(nameable) : null;
  const toggle = (list, setList, id) => setList(list.includes(id) ? list.filter((x) => x !== id) : list.length < MAX ? [...list, id] : list);
  const ready = Boolean(horseId && purpose && chosen.length >= 1 && to.length >= 1 && (purpose !== "other" || note.trim())
    && Array.isArray(onHorse) && chosen.every((id) => onHorse.some((doc) => doc.id === id))
    && to.every((id) => choices?.some((p) => p.user_id === id)));
  const submit = async (event) => {
    event.preventDefault();
    if (!ready || busy) return;
    const current = scope.capture();
    const contents = JSON.stringify([horseId, chosen, to, purpose, note.trim()]);
    if (attempt.current?.contents !== contents) attempt.current = { contents, id: newRequestId() };
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(HANDOFFS, { horse_id: horseId, document_ids: chosen, recipient_user_ids: to, purpose,
        purpose_note: note.trim() || null, request_id: attempt.current.id }, scope.requestConfig);
      if (!current()) return;
      attempt.current = null;
      onCreated(data);
      setHorseId(""); setChosen([]); setPurpose(""); setNote(""); setTo([]); readDocuments("");
      toast.success(`Documents handed off for ${data?.horse_name || "the horse"}.`);
    } catch (err) {
      if (!current()) return;
      if (!err?.response) { setError(LOST); onLost(); }
      else setError(detailText(err, "The documents could not be handed off. Check the choices and try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="mt-5 grid gap-3" data-testid="provider-document-handoff-form">
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="text-sm text-equine-inkMuted">
          Horse
          <select className="input w-full mt-1" value={horseId} onChange={(e) => {
            setHorseId(e.target.value); setChosen([]); setTo([]); readDocuments(e.target.value);
            if (e.target.value) recipients.read(e.target.value);
          }}>
            <option value="">Choose a shared horse</option>
            {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name || "A horse"}</option>)}
          </select>
        </label>
        <label className="text-sm text-equine-inkMuted">
          What they are for
          <select className="input w-full mt-1" value={purpose} onChange={(e) => setPurpose(e.target.value)}>
            <option value="">Choose a purpose</option>
            {Object.entries(PURPOSE_LABEL).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
      </div>
      <label className="text-sm text-equine-inkMuted">
        {purpose === "other" ? "Say what they are for" : "A note (optional)"}
        <input className="input w-full mt-1" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      {horseId ? (
        <fieldset className="grid gap-1" data-testid="provider-document-handoff-documents">
          <legend className="text-sm text-equine-inkMuted">Documents (up to {MAX})</legend>
          {onHorse === "failed" ? (
            <p className="text-sm text-equine-inkMuted" data-testid="provider-document-handoff-documents-failed">
              Your documents on this horse could not be read.{" "}
              <button type="button" className="underline" onClick={() => readDocuments(horseId)}>Try again</button>
            </p>
          ) : !Array.isArray(onHorse) ? (
            <p className="text-sm text-equine-inkMuted">Reading your documents on this horse…</p>
          ) : onHorse.length === 0 ? (
            <p className="text-sm text-equine-inkMuted" data-testid="provider-document-handoff-no-documents">
              You have no uploaded documents on this horse that can be handed off.
            </p>
          ) : onHorse.map((doc) => (
            <label key={doc.id} className="inline-flex items-center gap-2 text-sm text-equine-ink">
              <input type="checkbox" checked={chosen.includes(doc.id)} onChange={() => toggle(chosen, setChosen, doc.id)}
                disabled={!chosen.includes(doc.id) && chosen.length >= MAX} />
              {doc.title || doc.filename || "Document"}
            </label>
          ))}
        </fieldset>
      ) : null}
      {horseId ? (
        !messagingGranted ? (
          <p className="text-sm text-equine-inkMuted" data-testid="provider-document-handoff-no-messaging">
            The people documents can be handed to are listed through provider messaging, which your plan does not include
            now, so documents cannot be handed off here.
          </p>
        ) : people === "failed" ? (
          <p className="text-sm text-equine-inkMuted" data-testid="provider-document-handoff-people-failed">
            The people this horse's documents can be handed to could not be read.{" "}
            <button type="button" className="underline" onClick={() => recipients.read(horseId, true)}>Try again</button>
          </p>
        ) : !choices ? (
          <p className="text-sm text-equine-inkMuted">Reading who can receive them…</p>
        ) : choices.length === 0 ? (
          <p className="text-sm text-equine-inkMuted" data-testid="provider-document-handoff-nobody">
            Nobody connected to this horse can receive documents.
          </p>
        ) : (
          <fieldset className="grid gap-1" data-testid="provider-document-handoff-recipients">
            <legend className="text-sm text-equine-inkMuted">Who receives them (up to {MAX})</legend>
            {choices.map((person) => (
              <label key={person.user_id} className="inline-flex items-center gap-2 text-sm text-equine-ink">
                <input type="checkbox" checked={to.includes(person.user_id)} onChange={() => toggle(to, setTo, person.user_id)}
                  disabled={!to.includes(person.user_id) && to.length >= MAX} />
                {personLabel(person)}
              </label>
            ))}
          </fieldset>
        )
      ) : null}
      {error ? <p role="alert" className="text-sm text-equine-ink" data-testid="provider-document-handoff-error">{error}</p> : null}
      <div>
        <button type="submit" className="btn-primary text-sm" disabled={!ready || busy} data-testid="provider-document-handoff-submit">
          {busy ? "Handing off…" : "Hand off"}
        </button>
      </div>
    </form>
  );
}
