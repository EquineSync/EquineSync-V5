import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-38-R011, Trainer package T2: draft the training form from the trainer's own words.
// The server answers 404 while AI_FEATURES=assistant_training_log is off; then nothing shows.
// It only fills the form. The trainer reviews and saves; owner sharing, rating, safety stop
// and suitability are never drafted.
const ROOT = "/ai/training-log";
const FIELDS = ["date", "discipline", "exercises", "notes", "homework"];
// An answer this page refuses is definite: unlike a lost answer it frees the request and says so.
const refused = () => Object.assign(new Error("Draft mismatch"), { refused: true });
const newId = () => globalThis.crypto?.randomUUID?.() || `training-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export default function TrainingLogDraft({ horseId, fill }) {
  const { user } = useAuth() || {};
  const [may, setMay] = useState(false);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const pending = useRef(null);
  // A barn or account change drops any draft in flight (its answer is for the old context).
  const scope = useOperationalContext(() => { pending.current = null; setMay(false); setMessage(""); });
  const trainer = user?.role === "trainer";
  const horse = horseId && horseId !== "__none__" ? horseId : null;
  const chosen = useRef(horse);  // the horse on the form now, so a late answer for another horse is dropped
  chosen.current = horse;

  useEffect(() => {
    let live = true;
    setMay(false);
    if (!trainer || !horse) return undefined;
    api.get(`${ROOT}/capabilities`, { ...scope.requestConfig, params: { horse_id: horse } })
      .then(r => { if (live) setMay(Boolean(r.data?.enabled && r.data?.configured && r.data?.may_draft)); })
      .catch(() => { if (live) setMay(false); });
    return () => { live = false; };
  }, [trainer, horse, scope.requestConfig]);

  if (!may) return null;
  const draft = async () => {
    if (busy || words.trim().length < 3) return;
    // One request id per set of words, kept until it answers, so a retry never makes a second draft.
    if (!pending.current || pending.current.words !== words || pending.current.horse !== horse) {
      pending.current = { id: newId(), words, horse };
    }
    setBusy(true);
    const current = scope.capture();
    try {
      const { data } = await api.post(`${ROOT}/prepare`, { request_id: pending.current.id, horse_id: horse, words }, scope.requestConfig);
      if (!current()) return;
      if (chosen.current !== pending.current?.horse) { pending.current = null; setMessage("The horse changed, so that draft was not used."); return; }
      if (data?.saved !== false || data?.owner_visible !== false) throw refused();
      if (data.draft === null) {
        const status = data.job?.status;
        // Only a definite failure frees the request; a running or unknown job keeps it, so a retry never pays twice.
        if (status === "extraction_failed") { pending.current = null; setMessage("No draft was made. Fill in the form by hand, or try again."); }
        else if (status === "extraction_outcome_unknown") setMessage("The draft's outcome is unknown. Fill in the form by hand; editing your words starts a new draft, which may be charged again.");
        else setMessage("The draft is still being made. Try again in a moment to check it; no second draft is made.");
        return;
      }
      if (data.draft?.horse_id !== horse) throw refused();
      pending.current = null;
      const values = Object.fromEntries(FIELDS.filter(key => data.draft[key]).map(key => [key, data.draft[key]]));
      fill(values);
      setMessage(Object.keys(values).length
        ? "Filled from your words. Check every field before saving. Sharing with the owner stays off."
        : "Nothing could be drafted from those words. Fill in the form by hand.");
    } catch (error) {
      if (!current()) return;
      if (error?.refused) { pending.current = null; setMessage("No draft was made. Fill in the form by hand."); return; }
      const status = error?.response?.status;
      const code = error?.response?.data?.detail?.code;
      // An unknown provider outcome (502) or a receipt still being reconciled (503) keeps the request id,
      // so trying again reads the same result instead of paying for a second extraction.
      const keep = !status || (status === 502 && code !== "extraction_failed")
        || (status === 503 && code !== "ai_provider_not_configured" && code !== "training_log_draft_unavailable");
      setMessage(status === 503 && !keep ? "AI drafting is not configured here. Fill in the form by hand."
        : keep ? "The result is not known yet. Try again to check it; no second draft is made."
        : status === 409 ? "That draft request changed. Edit your words and try again."
        : "No draft was made. Fill in the form by hand.");
      if (!keep) pending.current = null;
    } finally {
      if (current()) setBusy(false);
    }
  };
  return <div className="mb-4 space-y-2" aria-label="Draft from your words">
    <label className="block text-[13px]">Describe the session in your own words
      <textarea className="w-full" rows={3} maxLength={6000} value={words} onChange={e => setWords(e.target.value)}
        placeholder="Flatwork 40 min, worked on transitions…" />
    </label>
    <button type="button" disabled={busy || words.trim().length < 3} onClick={draft}>{busy ? "Drafting…" : "Draft the form"}</button>
    <p className="text-[12px]">A young rider's name is left out of what is sent. Nothing is saved until you save the session.</p>
    {message && <p role="status">{message}</p>}
  </div>;
}
