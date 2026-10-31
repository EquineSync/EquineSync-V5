import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-38-R011, Owner package O2: draft a message to the trainer or barn from the owner's own words.
// The server answers 404 while AI_FEATURES=assistant_owner_message is off (and 403 without paid
// coverage); then nothing shows. It only fills the subject and message. The owner chooses who it
// goes to and sends it with the existing button; recipients are never drafted and nothing is sent here.
const ROOT = "/ai/owner-message";
const FIELDS = ["subject", "body"];
// An answer this page refuses is definite: unlike a lost answer it frees the request and says so.
const refused = () => Object.assign(new Error("Draft mismatch"), { refused: true });
const newId = () => globalThis.crypto?.randomUUID?.() || `message-${Date.now()}-${Math.random().toString(36).slice(2)}`;

export default function OwnerMessageDraft({ horseId, fill }) {
  const { user } = useAuth() || {};
  const [may, setMay] = useState(false);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const pending = useRef(null);
  // A barn or account change drops any draft in flight (its answer is for the old context).
  const scope = useOperationalContext(() => { pending.current = null; setMay(false); setMessage(""); setWords(""); setBusy(false); });
  const owner = user?.role === "horse_owner";
  const horse = horseId && horseId !== "__none__" ? horseId : null;
  const chosen = useRef(horse);  // the horse on the form now (or none), so a late answer for another is dropped
  chosen.current = horse;

  useEffect(() => {
    let live = true;
    setMay(false);
    if (!owner) return undefined;
    api.get(`${ROOT}/capabilities`, { ...scope.requestConfig, params: horse ? { horse_id: horse } : {} })
      .then(r => { if (live) setMay(Boolean(r.data?.enabled && r.data?.configured && r.data?.may_draft)); })
      .catch(() => { if (live) setMay(false); });
    return () => { live = false; };
  }, [owner, horse, scope.requestConfig]);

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
      if (data?.sent !== false || data?.recipients_drafted !== false) throw refused();
      if (data.draft === null) {
        const status = data.job?.status;
        // Only a definite failure frees the request; a running or unknown job keeps it, so a retry never pays twice.
        if (status === "extraction_failed") { pending.current = null; setMessage("No draft was made. Fill in the form by hand, or try again."); }
        else if (status === "extraction_outcome_unknown") setMessage("The draft's outcome is unknown. Fill in the form by hand; editing your words starts a new draft, which may be charged again.");
        else setMessage("The draft is still being made. Try again in a moment to check it; no second draft is made.");
        return;
      }
      if ((data.draft?.horse_id ?? null) !== horse) throw refused();
      const values = Object.fromEntries(FIELDS.filter(key => data.draft[key]).map(key => [key, data.draft[key]]));
      const used = Object.keys(values).length ? fill(values) : true;
      // A draft the compose box could not take (a send was held) keeps its request: trying again
      // replays the same draft instead of paying for a new one.
      if (used !== false) pending.current = null;
      setMessage(!Object.keys(values).length ? "Nothing could be drafted from those words. Write the message yourself."
        : used === false ? "Finish or check the message being sent before adding the draft."
        : "Added from your words. Read it, choose who it goes to, and send it yourself. Nothing has been sent.");
    } catch (error) {
      if (!current()) return;
      if (error?.refused) { pending.current = null; setMessage("No draft was made. Fill in the form by hand."); return; }
      const status = error?.response?.status;
      const code = error?.response?.data?.detail?.code;
      // An unknown provider outcome (502) or a receipt still being reconciled (503) keeps the request id,
      // so trying again reads the same result instead of paying for a second extraction.
      const keep = !status || (status === 502 && code !== "extraction_failed")
        || (status === 503 && code !== "ai_provider_not_configured" && code !== "owner_message_draft_unavailable");
      setMessage(status === 503 && !keep ? "AI drafting is not configured here. Fill in the form by hand."
        : keep ? "The result is not known yet. Try again to check it; no second draft is made."
        : status === 409 ? "That draft request changed. Edit your words and try again."
        : "No draft was made. Fill in the form by hand.");
      if (!keep) pending.current = null;
    } finally {
      if (current()) setBusy(false);
    }
  };
  return <div className="space-y-2" aria-label="Draft from your words">
    <label className="block text-[13px]">Say what you want to ask or tell, in your own words
      <textarea className="w-full" rows={2} maxLength={6000} value={words} onChange={e => setWords(e.target.value)}
        placeholder="Ask if June's Saturday lesson can move to Sunday…" />
    </label>
    <button type="button" disabled={busy || words.trim().length < 3} onClick={draft}>{busy ? "Drafting…" : "Draft my message"}</button>
    <p className="text-[12px]">A young rider's name is left out of what is sent. Nothing is sent until you press Send.</p>
    {message && <p role="status">{message}</p>}
  </div>;
}
