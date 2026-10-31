import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-38-R011, Barn Operations package B3: draft the incident form from the person's description.
// The server answers 404 while AI_FEATURES=assistant_incident_draft is off; then nothing shows.
// It only fills the form. The person reviews and submits; severity, follow-up and escalation
// are never drafted, and nobody is notified from here.
const ROOT = "/ai/incident-draft";
const FIELDS = ["type", "title", "occurred_at", "description"];
const STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
const TYPE_FACTS = { medication_error: "a medication error: choose that type and fill in what was given and the dose",
                     loose_horse: "a loose horse: choose that type and fill in where it was last seen and whether it is contained" };
// The device's local wall clock, as the form's datetime-local field reads it.
const deviceNow = () => { const d = new Date(), p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`; };
// An answer this page refuses is definite: unlike a lost answer it frees the request and says so.
const refused = () => Object.assign(new Error("Draft mismatch"), { refused: true });
const newId = () => globalThis.crypto?.randomUUID?.() || `incident-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export default function IncidentDraft({ horseId, fill }) {
  const { user } = useAuth() || {};
  const [may, setMay] = useState(false);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const pending = useRef(null);
  // A barn or account change drops any draft in flight (its answer is for the old context).
  const scope = useOperationalContext(() => { pending.current = null; setMay(false); setMessage(""); });
  const staff = STAFF.includes(user?.role);
  const horse = horseId && horseId !== "__none__" ? horseId : null;
  const chosen = useRef(horse);  // the horse on the form now (or none), so a late answer for another is dropped
  chosen.current = horse;

  useEffect(() => {
    let live = true;
    setMay(false);
    if (!staff) return undefined;
    api.get(`${ROOT}/capabilities`, { ...scope.requestConfig, params: horse ? { horse_id: horse } : {} })
      .then(r => { if (live) setMay(Boolean(r.data?.enabled && r.data?.configured && r.data?.may_draft)); })
      .catch(() => { if (live) setMay(false); });
    return () => { live = false; };
  }, [staff, horse, scope.requestConfig]);

  if (!may) return null;
  const draft = async () => {
    if (busy || words.trim().length < 3) return;
    // One request id per set of words, kept until it answers, so a retry never makes a second draft.
    if (!pending.current || pending.current.words !== words || pending.current.horse !== horse) {
      pending.current = { id: newId(), words, horse, now: deviceNow() };  // a retry asks with the same clock
    }
    setBusy(true);
    const current = scope.capture();
    try {
      const { data } = await api.post(`${ROOT}/prepare`, { request_id: pending.current.id, horse_id: horse, words, now_local: pending.current.now }, scope.requestConfig);
      if (!current()) return;
      if (chosen.current !== pending.current?.horse) { pending.current = null; setMessage("The horse changed, so that draft was not used."); return; }
      if (data?.saved !== false || data?.notified !== false || data?.severity_drafted !== false) throw refused();
      if (data.draft === null) {
        const status = data.job?.status;
        // Only a definite failure frees the request; a running or unknown job keeps it, so a retry never pays twice.
        if (status === "extraction_failed") { pending.current = null; setMessage("No draft was made. Fill in the form by hand, or try again."); }
        else if (status === "extraction_outcome_unknown") setMessage("The draft's outcome is unknown. Fill in the form by hand; editing your words starts a new draft, which may be charged again.");
        else setMessage("The draft is still being made. Try again in a moment to check it; no second draft is made.");
        return;
      }
      if ((data.draft?.horse_id ?? null) !== horse) throw refused();
      pending.current = null;
      const values = Object.fromEntries(FIELDS.filter(key => data.draft[key]).map(key => [key, data.draft[key]]));
      fill(values);
      const facts = TYPE_FACTS[data.suggested_type] ? ` This sounds like ${TYPE_FACTS[data.suggested_type]}.` : "";
      setMessage((Object.keys(values).length
        ? "Filled from your description. Check every field and set the severity yourself before saving. Nobody has been notified."
        : "Nothing could be drafted from that description. Fill in the form by hand.") + facts);
    } catch (error) {
      if (!current()) return;
      if (error?.refused) { pending.current = null; setMessage("No draft was made. Fill in the form by hand."); return; }
      const status = error?.response?.status;
      const code = error?.response?.data?.detail?.code;
      // An unknown provider outcome (502) or a receipt still being reconciled (503) keeps the request id,
      // so trying again reads the same result instead of paying for a second extraction.
      const keep = !status || (status === 502 && code !== "extraction_failed")
        || (status === 503 && code !== "ai_provider_not_configured" && code !== "incident_draft_unavailable");
      setMessage(status === 503 && !keep ? "AI drafting is not configured here. Fill in the form by hand."
        : keep ? "The result is not known yet. Try again to check it; no second draft is made."
        : status === 409 ? "That draft request changed. Edit your words and try again."
        : "No draft was made. Fill in the form by hand.");
      if (!keep) pending.current = null;
    } finally {
      if (current()) setBusy(false);
    }
  };
  return <div className="mb-4 space-y-2" aria-label="Draft from your description">
    <label className="block text-[13px]">Describe what happened in your own words
      <textarea className="w-full" rows={3} maxLength={6000} value={words} onChange={e => setWords(e.target.value)}
        placeholder="What happened, where, when, and who was there…" />
    </label>
    <button type="button" disabled={busy || words.trim().length < 3} onClick={draft}>{busy ? "Drafting…" : "Draft the form"}</button>
    <p className="text-[12px]">A young rider's name is left out of what is sent. Nothing is saved or sent until you save the report.</p>
    {message && <p role="status">{message}</p>}
  </div>;
}
