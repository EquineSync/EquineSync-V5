import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { amendmentRefusal } from "../lib/amendmentRefusal";
import { SIGNED_COPY_LABEL } from "./SignedCopyStatus";

// FF-30-R009 PR B (COMMS_FEATURES=agreement_amendments, with signature sending on): barn management's amendments of a
// signed agreement (core/agreement_amendments.py). Every version reads in words, never "accepted": an approved change
// is waiting for signature until its new request is signed, and both its dates are shown (lead, #1998 and #1999).
// Nothing here works out which version governs: the screens never use agreement_lifecycle's governing reads.
export const EFFECTS_MAX = 2000;

// A draft is declined at DocuSign by whoever declined it there, and nobody records who: its signer, a guardian, or the
// barn's own countersigner, so it never says (the lead on #2117).
const LAPSED = {
  voided: "Lapsed: its draft was voided",
  declined: "Lapsed: its draft was declined",
  expired: "Lapsed: its draft expired unsigned",
};
// A minor's agreement is decided and signed by any one of its verified guardians, never the minor (PR C2b): the staff
// read's by_guardians, and on an amendment's own draft, its guardian signer role.
const decider = guardians => (guardians ? "a guardian" : "the signer");

const approvedUnsigned = v => v.number > 1 && v.status === "accepted" && !v.effective_from_actual;
const signedChange = v => v.number > 1 && v.status === "accepted" && Boolean(v.effective_from_actual);

// A proposal is decided only on or before its date (agreement_lifecycle.decide); `today` is the server's day.
const pastDate = (v, today) => v.status === "proposed" && Boolean(today) && v.effective_from < today;

// FF-30-R006: a change that is signed but waits for its signed copy says where that copy stands (the read's `held`), in
// the words the agreement itself uses: "checking", or "not_checked", which is final, so staff end it.
function standing(v, today, guardians = false) {
  if (v.number === 1) return "Signed agreement";
  if (pastDate(v, today)) return "Its date has passed";
  if (v.status === "proposed") return `Waiting for ${decider(guardians)}'s decision`;
  if (approvedUnsigned(v)) return SIGNED_COPY_LABEL[v.held] || "Approved, waiting for signature";
  if (signedChange(v)) return "Signed";
  if (v.status === "declined") return `Declined by ${decider(guardians)}`;
  if (v.status === "withdrawn") return "Withdrawn";
  if (v.status === "lapsed") return LAPSED[v.lapsed_because] || "Lapsed before it was signed";
  return "Where it stands isn't known";
}

// The first change is change 1 on screen; version 1 is the signed agreement itself (the lead's review of #2009).
// Paths and keys keep the number stored.
const shownNumber = number => number - 1;

// onlyWithdraw: its signer can no longer open it, so proposing again would be refused (the lead's review of #2002).
function when(v, today, onlyWithdraw = false) {
  if (pastDate(v, today)) {
    return `It would have taken effect ${fmtDate(v.effective_from)}; it can't be approved now.`
      + (onlyWithdraw ? "" : " Withdraw it, then propose it again with a new date.");
  }
  if (v.status === "proposed") return `Would take effect ${fmtDate(v.effective_from)}, or the day it's signed if that's later.`;
  if (approvedUnsigned(v) && v.held === "not_checked") return null;
  if (approvedUnsigned(v) && v.held) {
    return `Once its signed copy is checked, it takes effect ${fmtDate(v.effective_from)}, or the day it was signed if that's later.`;
  }
  if (approvedUnsigned(v)) return `Takes effect ${fmtDate(v.effective_from)}, or the day it's signed if that's later.`;
  if (signedChange(v)) {
    return v.effective_from_actual === v.effective_from
      ? `Takes effect ${fmtDate(v.effective_from_actual)}.`
      : `Takes effect ${fmtDate(v.effective_from_actual)} (proposed for ${fmtDate(v.effective_from)}).`;
  }
  return null;
}

// An amendment's own draft request: what it is, and once it ended unsigned, that it lapsed and why (as the versions say).
function draftWords(request) {
  const { number, effective_from: startsOn } = request.amendment;
  const shown = shownNumber(number);
  // Who decided, as the draft records it; an older draft without that reads its signer roles.
  const decidedBy = request.amendment.decided_by;
  const guardians = decidedBy ? decidedBy === "guardians" : (request.signer_roles || []).includes("guardian");
  if (request.local_status === "completed") return `Change ${shown} to an earlier signed agreement.`;
  if (LAPSED[request.local_status]) {
    return `Change ${shown} to a signed agreement. ${LAPSED[request.local_status]}. The signed agreement stands.`;
  }
  return `Change ${shown} to a signed agreement, approved by ${guardians ? "a guardian" : "its signer"}. Once signed, it takes effect `
    + `${fmtDate(startsOn)}, or the day it's signed if that's later.`;
}

const TEXTS_UNREADABLE = "The stored texts of this agreement can't be read here, so a change can't be proposed.";

// refreshKey changes each time the page reads its request list again: an open panel then reads its versions again,
// keeping anything typed into a proposal.
export default function AgreementAmendments({ request, enabled, onChanged, refreshKey }) {
  const [open, setOpen] = useState(false);
  const [record, setRecord] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);   // an action's refusal, kept through the re-read that follows it
  const [readError, setReadError] = useState(null);   // the last read's failure, cleared by a read that succeeds
  const [busy, setBusy] = useState(false);
  const [proposing, setProposing] = useState(null);   // null, or { newest } once the stored texts are read
  const [startsOn, setStartsOn] = useState("");
  const [effects, setEffects] = useState("");
  // What the last action did: shown in the panel, and given focus when the control used is gone.
  const [notice, setNotice] = useState(null);
  const noticeRef = useRef(null);
  const panelRef = useRef(null);
  const latestRead = useRef(0);
  const listId = useId();
  const dateId = useId();
  const effectsId = useId();
  const countId = useId();
  const base = `/document-signatures/requests/${encodeURIComponent(request.id)}/amendments`;

  // Only the newest read is shown: an older one landing later changes nothing.
  const read = useCallback(async () => {
    const mine = ++latestRead.current;
    setLoading(true);
    try {
      const { data } = await api.get(base);
      if (mine === latestRead.current) {
        setRecord(data);
        setReadError(null);
      }
    } catch (err) {
      if (mine === latestRead.current) setReadError(amendmentRefusal(err, "Amendments couldn't be loaded. Try again."));
    } finally {
      if (mine === latestRead.current) setLoading(false);
    }
  }, [base]);

  const isOpen = useRef(open);
  isOpen.current = open;
  useEffect(() => {
    if (isOpen.current) read();
  }, [refreshKey, read]);

  useEffect(() => {
    // The control used is gone once the versions are read again: focus moves to what it did, unless the person moved
    // it elsewhere meanwhile.
    const active = document.activeElement;
    if (notice && (!active || active === document.body || panelRef.current?.contains(active))) noticeRef.current?.focus();
  }, [notice]);

  if (!enabled) return null;
  const draftNote = request.amendment && request.amends_request_id && (
    <p className="mt-2 text-sm text-equine-ink">{draftWords(request)}</p>
  );
  // A change that DocuSign reported an unknown status for can still have a further change, which staff end here first.
  const signed = request.local_status === "completed";
  const unknown = Boolean(request.amends_request_id) && request.local_status === "provider_attention";
  if (!(signed || unknown) || request.guardian_envelope_of) return draftNote || null;

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    setError(null);
    setReadError(null);
    setNotice(null);
    if (next) await read();
  };

  const act = async (path, done, fallback) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.post(`${base}/${path}`);
    } catch (err) {
      // Someone else may have acted meanwhile: the versions are read again, and the refusal stays said.
      const message = amendmentRefusal(err, fallback);
      await read();
      setError(message);
      setBusy(false);
      return;
    }
    await read();
    setNotice(done);
    setBusy(false);
    await onChanged?.();
  };

  const versions = record?.versions || [];
  // The version it was signed on comes from the read even before any change exists (no versions yet).
  const signedVersion = record?.signed_text_version;
  const today = record?.today;
  // With no change yet there's no record, so the signed agreement is listed from the read.
  const rows = versions.length || signedVersion == null || !signed ? versions
    : [{ number: 1, status: "accepted", text_version: signedVersion }];
  const waiting = versions.find(v => v.status === "proposed");
  const guardians = Boolean(record?.by_guardians);
  // Its signer can no longer open My Documents here: withdrawing it is the one answer that works (#2002 point 4).
  const cantOpen = Boolean(waiting) && record?.pending?.number === waiting.number && record.pending.signer_can_open === false;
  const unsigned = versions.find(approvedUnsigned);
  const amended = versions.find(signedChange);

  // Reads the stored texts; answers why they couldn't be read, or null.
  const readTexts = async () => {
    try {
      const { data } = await api.get(`/document-signatures/templates/${encodeURIComponent(request.template_id)}/texts`);
      const all = data.versions || [];
      const newest = all.find(v => v.version === data.latest_version) || all[0] || null;
      setProposing({ newest });
      setStartsOn(previous => previous || today || "");
      return null;
    } catch (err) {
      return amendmentRefusal(err, "The stored texts couldn't be loaded. Try again.", TEXTS_UNREADABLE);
    }
  };

  const startProposing = async () => {
    setError(null);
    setNotice(null);
    setError(await readTexts());
  };

  const propose = async event => {
    event.preventDefault();
    if (busy || !proposing?.newest) return;
    if (!startsOn) { setError("Choose the day it would take effect."); return; }
    if (!effects.trim()) { setError(guardians ? "Say what changes, for the guardians." : "Say what changes for the signer."); return; }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.post(base, { text_version_id: proposing.newest.id, text_sha256: proposing.newest.sha256,
        effective_from: startsOn, effects });
    } catch (err) {
      // What's on record is read again; the stored texts only when the refusal is about the text (another may be
      // newest now). What was typed stays, and a failed re-read is said beside the refusal.
      const message = amendmentRefusal(err, "The change couldn't be proposed. Try again.");
      const aboutText = err?.response?.data?.detail?.code === "text_not_current";
      await read();
      const textsFailure = aboutText ? await readTexts() : null;
      setError([message, textsFailure].filter(Boolean).join(" "));
      setBusy(false);
      return;
    }
    setProposing(null);
    setStartsOn("");
    setEffects("");
    await read();
    setNotice(`Proposed. It waits for ${decider(guardians)}'s decision.`);
    setBusy(false);
    await onChanged?.();
  };

  let proposeArea = null;
  if (record) {
    if (amended) {
      proposeArea = <p className="text-sm text-equine-ink">This agreement was amended and the change is signed: propose further changes to the newest signed agreement.</p>;
    } else if (unsigned) {
      proposeArea = (
        <p className="text-sm text-equine-ink">
          {unsigned.held === "not_checked" ? "To propose another change, void this one's draft."
            : unsigned.held ? "A change can be proposed once this one's signed copy is checked."
              : "A change can be proposed once this one is signed, or after it lapses."}
        </p>
      );
    } else if (waiting && cantOpen) {
      proposeArea = null;   // only withdrawing works: the change's own line says so
    } else if (waiting) {
      proposeArea = <p className="text-sm text-equine-ink">{`A change waits for ${decider(guardians)}'s decision. Withdraw it to propose another.`}</p>;
    } else if (record.may_propose === false) {
      // The server's own reason (a minor's, a fixed-term or lease agreement, no recorded text, the signer themself).
      proposeArea = <p className="text-sm text-equine-ink">{record.cannot_propose_because || "A change can't be proposed to this agreement here."}</p>;
    } else if (!proposing) {
      proposeArea = (
        <button type="button" onClick={startProposing} aria-label={`Propose a Change to ${request.display_name}`}
          className="btn-secondary text-sm py-2 px-4 min-h-11">Propose a Change</button>
      );
    } else if (!proposing.newest || proposing.newest.version <= signedVersion || proposing.newest.hash_verified === false) {
      // Both read the stored texts again on request: the date and explanation typed so far are kept.
      proposeArea = (
        <div className="space-y-2">
          <p className="text-sm text-equine-ink">
            {!proposing.newest || proposing.newest.version <= signedVersion
              ? "Store a newer text of this agreement before proposing a change."
              : "The newest stored text doesn't match its recorded hash, so it can't be proposed."}
          </p>
          <button type="button" onClick={startProposing} className="btn-secondary text-sm py-2 px-4 min-h-11">
            Check the Stored Texts Again
          </button>
        </div>
      );
    } else {
      proposeArea = (
        <form onSubmit={propose} className="space-y-2">
          <p className="text-sm text-equine-ink">Proposes stored text version {proposing.newest.version}, in place of version {signedVersion}.</p>
          <div>
            <label htmlFor={dateId} className="block text-sm text-equine-ink">Takes effect on</label>
            <input id={dateId} type="date" min={today} value={startsOn} onChange={e => setStartsOn(e.target.value)}
              className="input min-h-11" />
          </div>
          <div>
            <label htmlFor={effectsId} className="block text-sm text-equine-ink">{guardians ? "What changes, for the guardians" : "What changes for the signer"}</label>
            <textarea id={effectsId} value={effects} maxLength={EFFECTS_MAX} rows={3} aria-describedby={countId}
              onChange={e => setEffects(e.target.value)} className="input w-full" />
            <p id={countId} className="text-sm text-equine-inkMuted">
              {`${effects.length.toLocaleString("en-US")} of ${EFFECTS_MAX.toLocaleString("en-US")} characters`}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="submit" aria-disabled={busy || undefined} className="btn-primary text-sm py-2 px-4 min-h-11 aria-disabled:opacity-50">
              {busy ? "Proposing…" : "Propose Change"}
            </button>
            <button type="button" onClick={() => setProposing(null)} className="btn-secondary text-sm py-2 px-4 min-h-11">Cancel</button>
          </div>
        </form>
      );
    }
  }

  return (
    <div ref={panelRef} className="mt-2 space-y-2">
      {draftNote}
      <button type="button" onClick={toggle} aria-expanded={open} aria-controls={listId}
        aria-label={`${open ? "Hide Amendments" : "Amendments"}: ${request.display_name}`}
        className="btn-secondary text-sm py-2 px-4 min-h-11">
        {open ? "Hide Amendments" : "Amendments"}
      </button>
      {open && (
        <div id={listId} className="space-y-2" aria-busy={loading || busy || undefined}>
          {loading && !record && <p role="status" className="text-sm text-equine-inkMuted">Loading amendments…</p>}
          {record && (signed || rows.length > 0) && (
            <ul aria-label={`Versions of ${request.display_name}`} className="space-y-2">
              {rows.map(v => (
                <li key={v.number} className="rounded-lg border border-equine-hairline p-2">
                  <p className="text-sm text-equine-ink font-medium">
                    {when(v, today, cantOpen) ? `${standing(v, today, guardians)}. ${when(v, today, cantOpen)}` : standing(v, today, guardians)}
                  </p>
                  <p className="text-sm text-equine-inkMuted">Stored text version {v.text_version}</p>
                  {v.number > 1 && v.effects && <p className="text-[14px] text-equine-ink break-words whitespace-pre-wrap">What changes: {v.effects}</p>}
                  {v.status === "proposed" && record.pending?.number === v.number && record.pending.signer_told === false
                    && !cantOpen && (
                    <p className="text-sm text-equine-ink">
                      {guardians ? "Not every guardian who decides was told in the app. " : "The signer wasn't told in the app. "}
                      Tell them another way, or withdraw it and propose again.
                    </p>
                  )}
                  {v.status === "proposed" && record.pending?.number === v.number && record.pending.signer_can_open === false && (
                    <p className="text-sm text-equine-ink">
                      {guardians ? "None of the child's guardians passes the guardian check with an account that can sign in here now, so none can approve this change."
                        : "The signer can no longer open My Documents in this barn, so they can't approve this change."}
                      {" "}Withdraw it.
                    </p>
                  )}
                  {v.status === "proposed" && (
                    <button type="button" onClick={() => act(`${v.number}/withdraw`, `Change ${shownNumber(v.number)} was withdrawn.`, "It couldn't be withdrawn. Try again.")}
                      aria-disabled={busy || undefined} aria-label={`Withdraw change ${shownNumber(v.number)}`}
                      className="btn-secondary text-sm py-2 px-4 min-h-11 mt-1 aria-disabled:opacity-50">Withdraw</button>
                  )}
                  {approvedUnsigned(v) && v.held !== "checking" && (
                    <button type="button" onClick={() => act(`${v.number}/void-draft`, `The draft of change ${shownNumber(v.number)} was voided.`, "Its draft couldn't be voided. Try again.")}
                      aria-disabled={busy || undefined} aria-label={`Void This Draft of change ${shownNumber(v.number)}`}
                      className="btn-secondary text-sm py-2 px-4 min-h-11 mt-1 aria-disabled:opacity-50">Void This Draft</button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {notice && <p ref={noticeRef} tabIndex={-1} className="text-sm text-equine-ink">{notice}</p>}
          {proposeArea}
          {readError && <div role="alert" className="text-sm text-equine-clay">{readError}</div>}
          {error && <div role="alert" className="text-sm text-equine-clay">{error}</div>}
        </div>
      )}
    </div>
  );
}
