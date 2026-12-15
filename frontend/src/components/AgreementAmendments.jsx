import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { amendmentRefusal } from "../lib/amendmentRefusal";

// FF-30-R009 PR B (COMMS_FEATURES=agreement_amendments, with signature sending on): barn management's amendments of a
// signed agreement (core/agreement_amendments.py). Every version reads in words, never "accepted": an approved change
// is waiting for signature until its new request is signed, and both its dates are shown (lead, #1998 and #1999).
// Nothing here works out which version governs: the screens never use agreement_lifecycle's governing reads.
export const EFFECTS_MAX = 2000;

const LAPSED = {
  voided: "Lapsed: its draft was voided before it was signed",
  declined: "Lapsed: the signer declined its draft",
  expired: "Lapsed: its draft expired unsigned",
};

const approvedUnsigned = v => v.number > 1 && v.status === "accepted" && !v.effective_from_actual;
const signedChange = v => v.number > 1 && v.status === "accepted" && Boolean(v.effective_from_actual);

function standing(v) {
  if (v.number === 1) return "Signed agreement";
  if (v.status === "proposed") return "Waiting for the signer's decision";
  if (approvedUnsigned(v)) return "Approved, waiting for signature";
  if (signedChange(v)) return "Signed";
  if (v.status === "declined") return "Declined by the signer";
  if (v.status === "withdrawn") return "Withdrawn";
  if (v.status === "lapsed") return LAPSED[v.lapsed_because] || "Lapsed before it was signed";
  return "Where it stands isn't known";
}

function when(v) {
  if (v.status === "proposed") return `Would take effect ${fmtDate(v.effective_from)}, or the day it's signed if that's later.`;
  if (approvedUnsigned(v)) return `Takes effect ${fmtDate(v.effective_from)}, or the day it's signed if that's later.`;
  if (signedChange(v)) return `Takes effect ${fmtDate(v.effective_from_actual)} (proposed for ${fmtDate(v.effective_from)}).`;
  return null;
}

const localToday = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

// refreshKey changes each time the page reads its request list again: an open panel then reads its versions again,
// keeping anything typed into a proposal.
export default function AgreementAmendments({ request, enabled, onChanged, refreshKey }) {
  const [open, setOpen] = useState(false);
  const [record, setRecord] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [proposing, setProposing] = useState(null);   // null, or { newest } once the stored texts are read
  const [startsOn, setStartsOn] = useState("");
  const [effects, setEffects] = useState("");
  const listId = useId();
  const dateId = useId();
  const effectsId = useId();
  const countId = useId();
  const base = `/document-signatures/requests/${encodeURIComponent(request.id)}/amendments`;

  const read = useCallback(async () => {
    setLoading(true);
    try {
      const { data } = await api.get(base);
      setRecord(data);
      setError(null);
    } catch (err) {
      setError(amendmentRefusal(err, "Amendments couldn't be loaded. Try again."));
    } finally {
      setLoading(false);
    }
  }, [base]);

  const isOpen = useRef(open);
  isOpen.current = open;
  useEffect(() => {
    if (isOpen.current) read();
  }, [refreshKey, read]);

  if (!enabled) return null;
  const draftNote = request.amendment && request.amends_request_id && (
    <p className="mt-2 text-[12.5px] text-equine-ink">
      {request.local_status === "completed"
        ? `Change ${request.amendment.number} to an earlier signed agreement.`
        : `Change ${request.amendment.number} to a signed agreement, approved by its signer. Once signed, it takes effect `
          + `${fmtDate(request.amendment.effective_from)}, or the day it's signed if that's later.`}
    </p>
  );
  if (request.local_status !== "completed" || request.guardian_envelope_of) return draftNote || null;

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (next) await read();
  };

  const act = async (path, done, fallback) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`${base}/${path}`);
      toast.success(done);
      await read();
      await onChanged?.();
    } catch (err) {
      setError(amendmentRefusal(err, fallback));
    } finally {
      setBusy(false);
    }
  };

  const versions = record?.versions || [];
  // The version it was signed on comes from the read even before any change exists (no versions yet).
  const signedVersion = record?.signed_text_version;
  const waiting = versions.find(v => v.status === "proposed");
  const unsigned = versions.find(approvedUnsigned);
  const amended = versions.find(signedChange);

  const startProposing = async () => {
    setError(null);
    try {
      const { data } = await api.get(`/document-signatures/templates/${encodeURIComponent(request.template_id)}/texts`);
      const all = data.versions || [];
      const newest = all.find(v => v.version === data.latest_version) || all[0] || null;
      setProposing({ newest });
    } catch (err) {
      setError(amendmentRefusal(err, "The stored texts couldn't be loaded. Try again."));
    }
  };

  const propose = async event => {
    event.preventDefault();
    if (busy || !proposing?.newest) return;
    if (!startsOn) { setError("Choose the day it would take effect."); return; }
    if (!effects.trim()) { setError("Say what changes for the signer."); return; }
    setBusy(true);
    setError(null);
    try {
      await api.post(base, { text_version_id: proposing.newest.id, text_sha256: proposing.newest.sha256,
        effective_from: startsOn, effects });
      toast.success("Proposed. It waits for the signer's decision.");
      setProposing(null);
      setStartsOn("");
      setEffects("");
      await read();
      await onChanged?.();
    } catch (err) {
      setError(amendmentRefusal(err, "The change couldn't be proposed. Try again."));
    } finally {
      setBusy(false);
    }
  };

  let proposeArea = null;
  if (record) {
    if (amended) {
      proposeArea = <p className="text-[12.5px] text-equine-ink">This agreement was amended and the change is signed: propose further changes to the newest signed agreement.</p>;
    } else if (unsigned) {
      proposeArea = <p className="text-[12.5px] text-equine-ink">A change can be proposed once this one is signed, or after it lapses.</p>;
    } else if (waiting) {
      proposeArea = <p className="text-[12.5px] text-equine-ink">A change waits for the signer's decision. Withdraw it to propose another.</p>;
    } else if (signedVersion == null) {
      proposeArea = <p className="text-[12.5px] text-equine-ink">This agreement has no record of the text it was signed with, so it can't be amended here.</p>;
    } else if (!proposing) {
      proposeArea = (
        <button type="button" onClick={startProposing} aria-label={`Propose a change to ${request.display_name}`}
          className="btn-secondary text-[12px] py-2 px-4 min-h-11">Propose a change</button>
      );
    } else if (!proposing.newest || proposing.newest.version <= signedVersion || proposing.newest.hash_verified === false) {
      // Both read the stored texts again on request: the date and explanation typed so far are kept.
      proposeArea = (
        <div className="space-y-2">
          <p className="text-[12.5px] text-equine-ink">
            {!proposing.newest || proposing.newest.version <= signedVersion
              ? "Store a newer text of this agreement before proposing a change."
              : "The newest stored text doesn't match its recorded hash, so it can't be proposed."}
          </p>
          <button type="button" onClick={startProposing} className="btn-secondary text-[12px] py-2 px-4 min-h-11">
            Check the stored texts again
          </button>
        </div>
      );
    } else {
      proposeArea = (
        <form onSubmit={propose} className="space-y-2">
          <p className="text-[12.5px] text-equine-ink">Proposes stored text version {proposing.newest.version}, in place of version {signedVersion}.</p>
          <div>
            <label htmlFor={dateId} className="block text-[12.5px] text-equine-ink">Takes effect on</label>
            <input id={dateId} type="date" min={localToday()} value={startsOn} onChange={e => setStartsOn(e.target.value)}
              className="input min-h-11" />
          </div>
          <div>
            <label htmlFor={effectsId} className="block text-[12.5px] text-equine-ink">What changes for the signer</label>
            <textarea id={effectsId} value={effects} maxLength={EFFECTS_MAX} rows={3} aria-describedby={countId}
              onChange={e => setEffects(e.target.value)} className="input w-full" />
            <p id={countId} className="text-[12px] text-equine-inkMuted">
              {`${effects.length.toLocaleString("en-US")} of ${EFFECTS_MAX.toLocaleString("en-US")} characters`}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="submit" aria-disabled={busy || undefined} className="btn-primary text-[12px] py-2 px-4 min-h-11 aria-disabled:opacity-50">
              {busy ? "Proposing…" : "Propose change"}
            </button>
            <button type="button" onClick={() => setProposing(null)} className="btn-secondary text-[12px] py-2 px-4 min-h-11">Cancel</button>
          </div>
        </form>
      );
    }
  }

  return (
    <div className="mt-2 space-y-2">
      {draftNote}
      <button type="button" onClick={toggle} aria-expanded={open} aria-controls={listId}
        aria-label={`Amendments: ${request.display_name}`} className="btn-secondary text-[12px] py-2 px-4 min-h-11">
        {open ? "Hide amendments" : "Amendments"}
      </button>
      {open && (
        <div id={listId} className="space-y-2" aria-busy={loading || busy || undefined}>
          {loading && !record && <p role="status" className="text-[12.5px] text-equine-inkMuted">Loading amendments…</p>}
          {record && (
            <ul aria-label={`Versions of ${request.display_name}`} className="space-y-2">
              {versions.map(v => (
                <li key={v.number} className="rounded-lg border border-equine-hairline p-2">
                  <p className="text-[12.5px] text-equine-ink font-medium">
                    {when(v) ? `${standing(v)}. ${when(v)}` : standing(v)}
                  </p>
                  <p className="text-[12px] text-equine-inkMuted">Stored text version {v.text_version}</p>
                  {v.number > 1 && v.effects && <p className="text-[12.5px] text-equine-ink break-words">What changes: {v.effects}</p>}
                  {v.status === "proposed" && (
                    <button type="button" onClick={() => act(`${v.number}/withdraw`, "Withdrawn.", "It couldn't be withdrawn. Try again.")}
                      aria-disabled={busy || undefined} aria-label={`Withdraw change ${v.number}`}
                      className="btn-secondary text-[12px] py-2 px-4 min-h-11 mt-1 aria-disabled:opacity-50">Withdraw</button>
                  )}
                  {approvedUnsigned(v) && (
                    <button type="button" onClick={() => act(`${v.number}/void-draft`, "Its draft was voided.", "Its draft couldn't be voided. Try again.")}
                      aria-disabled={busy || undefined} aria-label={`Void the unsent draft of change ${v.number}`}
                      className="btn-secondary text-[12px] py-2 px-4 min-h-11 mt-1 aria-disabled:opacity-50">Void the unsent draft</button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {proposeArea}
          {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
        </div>
      )}
    </div>
  );
}
