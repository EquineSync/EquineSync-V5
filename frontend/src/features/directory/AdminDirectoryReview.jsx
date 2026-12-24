/**
 * AdminDirectoryReview — the provider directory's platform review (FF-27-R003, R005, R011), a section of
 * AdminCredentials (/admin/portal/credentials, the same reader roles as the directory queue).
 *
 * The server decides what is allowed (routes/provider_directory.py): super_admin, platform_admin and support_admin
 * read the queue and a listing's held reviews; only super_admin and platform_admin publish, reject, restrict and
 * lift, never on their own listing, and each of those needs a fresh step-up (AdminLayout opens the code box and the
 * reviewer sends again, so this keeps what was typed). Every route answers 404 while PROVIDER_FEATURES omits
 * `directory`, and the section stays away until the queue has answered; reviews show only once a reviews route has
 * answered (they also need `directory_reviews`). Held reviews come with the queue while reviews are on (FF-27-R005):
 * only these admins see who wrote one, and a decider publishes or rejects each with a reason, never on their own
 * listing or their own review. Appeals come with the queue too (FF-27-R011): one written appeal per restriction and per
 * review that wasn't published, decided with a reason by an admin other than the one who decided first, never on their
 * own listing or their own appeal; the server leaves those out of the reader's list. No route notifies anyone.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate } from "../../lib/api";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { ADMIN, CATEGORY_LABEL, FIELDS, LISTING_STATE, MY_REVIEWS, REVIEW_BASIS, REVIEW_STATUS, VERSION_STATUS, identityKey, labelOf, monthWords, refusal, switchedOff, valueWords } from "./directoryShared";

// core/provider_directory.py DECIDER_ROLES (founder Q24-1, 15 Nov 2026: "platform only").
const DECIDER_ROLES = ["super_admin", "platform_admin"];
const FIELD = "w-full rounded-lg border border-equinesync-graphite/20 bg-white px-3 py-2 text-sm text-equinesync-graphite";
const LABEL = "block text-sm text-equinesync-graphite/70";
const NOTE = "text-sm text-equinesync-graphite/75";
const BUTTON = "px-4 py-2 rounded-lg text-sm bg-equinesync-graphite text-equinesync-frost disabled:opacity-50";
const STEP_UP = (verb) => `Enter your authenticator code in the box that opened, then press ${verb} again. Nothing was saved yet.`;
const EMPTY_DECISION = { decision: null, reason: "" };
const EMPTY_APPEAL = { outcome: null, reason: "" };
// FF-27-R011: what deciding an appeal does, by what was appealed (core decide_appeal: uphold keeps the first decision,
// overturn lifts the restriction or publishes the review in the same step).
const APPEAL_OUTCOMES = {
  restriction: [["uphold", "Keep Restriction"], ["overturn", "Lift Restriction"]],
  review: [["uphold", "Keep Unpublished"], ["overturn", "Publish Review"]],
};
const APPEAL_DONE = {
  restriction: {
    uphold: "Kept: the listing stays restricted. Nobody is notified; the provider sees your reason on their listing card.",
    overturn: "Lifted: the listing is back to its state before the restriction. Nobody is notified; the provider sees your reason on their listing card.",
  },
  review: {
    uphold: "Kept: the review stays unpublished. Nobody is notified; the writer sees your reason with their review.",
    overturn: "Published: the listing shows this review's rating, words and month. Nobody is notified; the writer sees your reason with their review.",
  },
};
const appealRow = (row) => Boolean(row) && typeof row === "object" && typeof row.id === "string" && Boolean(APPEAL_OUTCOMES[row.kind]);
const EMPTY_TOOL = { action: null, reason: "", notice: "" };
const DIRECTORY_OFF = "The provider directory is switched off in this environment.";
// After a 409 the queue is read again, and the notice ends with how the queue's read went. It is said from `failed`
// (the last read that was heard) once the re-read has come back: so it never says "read again" over a queue that
// was not, and it stops saying "could not be read again" once Try again has read it. If Try again is pressed while
// the re-read is out, the re-read's answer is not heard (load: only the latest read sent is), so the notice shows
// with the `failed` of before until that later read answers, and is then its.
const NOT_READ_AGAIN = "The queue could not be read again, so what is listed may be out of date.";
const REREAD = {
  decision: (failed) => (failed ? NOT_READ_AGAIN : "The queue was read again."),
  tool: (failed) => (failed ? `Nothing was changed. ${NOT_READ_AGAIN}` : "Nothing was changed; the queue was read again."),
};
const noticeWords = (notice, failed) => (notice?.reread ? `${notice.words} ${REREAD[notice.reread](failed)}` : notice);

function Fields({ fields }) {
  const shown = FIELDS.filter((field) => fields && fields[field.name] && typeof fields[field.name] === "object");
  return (
    <dl className="grid gap-1">
      {shown.map((field) => (
        <div key={field.name} className="text-sm text-equinesync-graphite break-words">
          <dt className="inline text-equinesync-graphite/70">{field.label}: </dt>
          <dd className="inline">{valueWords(fields[field.name].value)}</dd>
          <span className="text-equinesync-graphite/70"> ({fields[field.name].public ? "public: shown in search once published" : "private: never shown in search"})</span>
        </div>
      ))}
    </dl>
  );
}

// A person, barn or role change remounts the section, so it reads afresh (useOperationalContext seals it otherwise).
export default function AdminDirectoryReview() {
  const { user } = useAuth() || {};
  return <DirectoryReview key={identityKey(user, activeBarn?.get?.())} />;
}

function DirectoryReview() {
  const { user } = useAuth() || {};
  const decides = DECIDER_ROLES.includes(user?.platform_role);
  const [items, setItems] = useState(null);
  const [available, setAvailable] = useState(false);
  const [off, setOff] = useState(null);           // the switch went off after the section had shown: say so
  const [reviewsOn, setReviewsOn] = useState(false);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(null);
  const [decision, setDecision] = useState(EMPTY_DECISION);
  const [decisionNotice, setDecisionNotice] = useState(null);
  const [listingId, setListingId] = useState("");
  const [tool, setTool] = useState(EMPTY_TOOL);
  const [toolNotice, setToolNotice] = useState(null);
  const [result, setResult] = useState(null);
  const [reviews, setReviews] = useState(null);
  const [held, setHeld] = useState(null);         // held reviews from the queue's answer; null while reviews are off
  const [heldOpen, setHeldOpen] = useState(null);
  const [heldDecision, setHeldDecision] = useState(EMPTY_DECISION);
  const [heldNotice, setHeldNotice] = useState(null);
  const [appeals, setAppeals] = useState(null);   // waiting appeals from the queue's answer; null from a server without them
  const [appealOpen, setAppealOpen] = useState(null);
  const [appealDecision, setAppealDecision] = useState(EMPTY_APPEAL);
  const [appealNotice, setAppealNotice] = useState(null);
  const [working, setWorking] = useState(null);
  const loaded = useRef(false);   // the section shows only after the queue has answered once
  const busy = useRef(false);     // one write at a time, even between two taps in the same frame
  const reads = useRef(0);        // the queue's reads, counted as they are sent: only the latest one sent is heard
  const { capture, requestConfig } = useOperationalContext(() => {
    setItems(null); setAvailable(false); setOff(null); setReviewsOn(false); loaded.current = false; busy.current = false; setWorking(null);
    setHeld(null); setAppeals(null);
  });

  // Once the section has shown, a switch turned off is said in words, not left as a section that vanished.
  const switchOff = (words) => { setOff(words); setReviewsOn(false); };

  // Answers "off" when the queue route says the switch is off, so a caller can tell the two switches apart.
  // Try again can send a read while another is out. An answer to a read that is no longer the latest sent is dropped,
  // so the list and `failed` are always the latest read's, and a notice never calls an earlier read "read again".
  const load = useCallback(async () => {
    const current = capture();
    reads.current += 1;
    const sent = reads.current;
    const latest = () => current() && sent === reads.current;
    try {
      const { data } = await api.get(`${ADMIN}/queue`, requestConfig);
      if (!latest()) return null;
      if (!Array.isArray(data?.items)) { if (loaded.current) setFailed(true); return null; }   // not this route's answer
      loaded.current = true;
      setItems(data.items); setAvailable(true); setFailed(false);
      setHeld(Array.isArray(data.held_reviews) ? data.held_reviews.filter((row) => row && typeof row === "object" && row.id) : null);
      setAppeals(Array.isArray(data.appeals) ? data.appeals.filter(appealRow) : null);
      return "ok";
    } catch (error) {
      if (!latest()) return null;
      if (switchedOff(error)) {
        if (loaded.current) { setOff(DIRECTORY_OFF); setReviewsOn(false); } else setAvailable(false);
        return "off";
      }
      if (loaded.current) setFailed(true);   // a failed first read says nothing about the switch: the section stays away
      return null;
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  // Held reviews need `directory_reviews` too (routes/provider_directory.py reviews_gated). The only reviews route that
  // needs no listing id is the signed-in person's own list, so it says whether the switch is on.
  const probeReviews = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(MY_REVIEWS, requestConfig);
      if (current()) setReviewsOn(Array.isArray(data?.items));
    } catch {
      if (current()) setReviewsOn(false);
    }
  }, [capture, requestConfig]);
  useEffect(() => { if (available) probeReviews(); }, [available, probeReviews]);

  const offIfSwitched = (error, words) => {
    if (!switchedOff(error)) return false;
    switchOff(words);
    return true;
  };

  const choose = (row) => {
    if (busy.current) return;
    setOpen(open === row.id ? null : row.id); setDecision(EMPTY_DECISION); setDecisionNotice(null);
  };

  const decide = async (event, row) => {
    event.preventDefault();
    if (busy.current || !decision.decision || !decision.reason.trim()) return;
    const current = capture();
    busy.current = true; setWorking("decision"); setDecisionNotice(null);
    try {
      await api.post(`${ADMIN}/versions/${encodeURIComponent(row.id)}/decision`, { decision: decision.decision, reason: decision.reason.trim() }, requestConfig);
      if (!current()) return;
      toast.success(decision.decision === "publish"
        ? "Published: search shows this version's public fields. Nobody is notified; the provider sees it on their listing card."
        : "Rejected. Nothing in search changed. Nobody is notified; the provider sees your reason on their listing card.");
      setDecision(EMPTY_DECISION); setOpen(null);
      await load();
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (privilegedSessionCode(error) === "step_up_required") {
        setDecisionNotice(STEP_UP("Save"));
      } else if (offIfSwitched(error, `${DIRECTORY_OFF} Nothing was saved.`)) {
        return;
      } else if (status === 409 || status === 404) {
        // It changed since it was shown, so the queue is read again. What was typed stays: while the version is still
        // listed its form is still on screen, and the reviewer can decide again without typing it twice. When the
        // version has left the queue its form is gone with it, and opening any version starts an empty form (choose).
        const words = refusal(error, "This version changed.");
        await load();   // if this says the directory is switched off, the section shows only those words
        if (!current()) return;
        setDecisionNotice({ words, reread: "decision" });
      } else {
        setDecisionNotice(refusal(error, "The decision could not be saved."));
      }
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  const chooseHeld = (row) => {
    if (busy.current) return;
    setHeldOpen(heldOpen === row.id ? null : row.id); setHeldDecision(EMPTY_DECISION); setHeldNotice(null);
  };

  const decideHeld = async (event, row) => {
    event.preventDefault();
    if (busy.current || !heldDecision.decision || !heldDecision.reason.trim()) return;
    const current = capture();
    busy.current = true; setWorking("held"); setHeldNotice(null);
    try {
      await api.post(`${ADMIN}/reviews/${encodeURIComponent(row.id)}/decision`, { decision: heldDecision.decision, reason: heldDecision.reason.trim() }, requestConfig);
      if (!current()) return;
      toast.success(heldDecision.decision === "publish"
        ? "Published: the listing shows this review's rating, words and month. Nobody is notified."
        : "Rejected: the review isn't shown. Nobody is notified; the writer sees your reason with their review.");
      setHeldDecision(EMPTY_DECISION); setHeldOpen(null);
      await load();
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (privilegedSessionCode(error) === "step_up_required") {
        setHeldNotice(STEP_UP("Save"));
      } else if (switchedOff(error)) {
        // Either switch answers this way: the queue says which. With the directory on, only reviews are off, and the
        // queue's answer then carries no held reviews, so their block goes and the words show in a toast.
        if (await load() !== "off" && current()) {
          setReviewsOn(false); setHeldOpen(null);
          toast.error("Reviews aren't switched on in this environment. Nothing was saved.");
        }
      } else if (status === 409 || status === 404) {
        // Decided already, or gone: the queue is read again, and what was typed stays while the review is still held.
        const words = refusal(error, "This review changed.");
        await load();
        if (!current()) return;
        setHeldNotice({ words, reread: "decision" });
      } else {
        setHeldNotice(refusal(error, "The decision could not be saved."));
      }
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  const chooseAppeal = (row) => {
    if (busy.current) return;
    setAppealOpen(appealOpen === row.id ? null : row.id); setAppealDecision(EMPTY_APPEAL); setAppealNotice(null);
  };

  const decideAppeal = async (event, row) => {
    event.preventDefault();
    if (busy.current || !appealDecision.outcome || !appealDecision.reason.trim()) return;
    const current = capture();
    const { outcome } = appealDecision;
    busy.current = true; setWorking("appeal"); setAppealNotice(null);
    try {
      await api.post(`${ADMIN}/appeals/${encodeURIComponent(row.id)}/decision`, { outcome, reason: appealDecision.reason.trim() }, requestConfig);
      if (!current()) return;
      toast.success(APPEAL_DONE[row.kind][outcome]);
      setAppealDecision(EMPTY_APPEAL); setAppealOpen(null);
      await load();
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (privilegedSessionCode(error) === "step_up_required") {
        setAppealNotice(STEP_UP("Save"));
      } else if (switchedOff(error)) {
        // Either switch answers this way: the queue says which. With the directory on, only reviews are off, and the
        // queue's answer then carries no review appeals, so this one goes and the words show in a toast.
        if (await load() !== "off" && current()) {
          setReviewsOn(false); setAppealOpen(null);
          toast.error("Reviews aren't switched on in this environment. Nothing was saved.");
        }
      } else if (status === 409 || status === 404) {
        // Decided already, lifted meanwhile, or gone: the queue is read again, and what was typed stays while the appeal
        // is still listed.
        const words = refusal(error, "This appeal changed.");
        await load();
        if (!current()) return;
        setAppealNotice({ words, reread: "decision" });
      } else {
        setAppealNotice(refusal(error, "The decision could not be saved."));
      }
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  const target = listingId.trim();
  const pickTool = (action) => { if (busy.current) return; setTool({ ...EMPTY_TOOL, action }); setToolNotice(null); };

  const sendTool = async (event) => {
    event.preventDefault();
    const { action } = tool;
    const ready = action === "restrict" ? tool.reason.trim() && tool.notice.trim() : tool.reason.trim();
    if (busy.current || !target || !ready) return;
    const current = capture();
    busy.current = true; setWorking(action); setToolNotice(null);
    const body = action === "restrict" ? { reason: tool.reason.trim(), notice: tool.notice.trim() } : { reason: tool.reason.trim() };
    try {
      const { data } = await api.post(`${ADMIN}/listings/${encodeURIComponent(target)}/${action}`, body, requestConfig);
      if (!current()) return;
      setResult(data && typeof data === "object" && !Array.isArray(data) ? data : null);
      setTool(EMPTY_TOOL);
      toast.success(action === "restrict"
        ? "Restricted: the listing is out of search. Nobody is notified; the provider sees your notice on their listing card."
        : "Restriction lifted. Nobody is notified.");
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      const verb = action === "restrict" ? "Restrict" : "Lift";
      if (privilegedSessionCode(error) === "step_up_required") {
        setToolNotice(STEP_UP(verb));
      } else if (offIfSwitched(error, `${DIRECTORY_OFF} Nothing was saved.`)) {
        return;
      } else if (status === 409) {
        // The listing changed: what was typed answered the old listing, so it goes and the queue is read again.
        setTool(EMPTY_TOOL);
        const words = refusal(error, "This listing changed.");
        await load();
        if (!current()) return;
        setToolNotice({ words, reread: "tool" });
      } else {
        setToolNotice(refusal(error, action === "restrict" ? "The listing could not be restricted." : "The restriction could not be lifted."));
      }
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  const readReviews = async () => {
    if (busy.current || !target) return;
    const current = capture();
    busy.current = true; setWorking("reviews"); setToolNotice(null); setReviews(null);
    try {
      const { data } = await api.get(`${ADMIN}/listings/${encodeURIComponent(target)}/reviews`, requestConfig);
      if (!current()) return;
      if (!Array.isArray(data?.items)) { setToolNotice("The reviews could not be read."); return; }
      setReviews({ listingId: target, items: data.items });
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) {
        // Either switch answers this way: the queue says which. With the directory on, only held reviews are off.
        if (await load() !== "off" && current()) {
          setReviewsOn(false);
          setToolNotice("Reviews aren't switched on in this environment.");
        }
      } else {
        setToolNotice(refusal(error, "The reviews could not be read."));
      }
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  if (off) {
    return (
      <section className="mt-10" data-testid="admin-directory">
        <h2 className="font-display text-xl text-equinesync-graphite">Provider directory listings</h2>
        <p className="mt-2 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-sm text-equinesync-graphite/80" data-testid="admin-directory-off">{off}</p>
      </section>
    );
  }
  if (!available || !items) return null;
  const toolReady = tool.action === "restrict" ? tool.reason.trim() && tool.notice.trim() : tool.reason.trim();
  const resultWords = result ? labelOf(LISTING_STATE, result.state)[1] : null;

  return (
    <section className="mt-10" data-testid="admin-directory">
      <div className="mb-4">
        <h2 className="font-display text-xl text-equinesync-graphite">Provider directory listings</h2>
        <p className="text-sm text-equinesync-graphite/70 mt-1 max-w-2xl">
          Versions providers sent for review, oldest first. Publishing puts the version's public fields in search; rejecting
          changes nothing in search. Either way the provider sees the decision and your reason on their listing card.
          Nobody is notified.
        </p>
        {!decides && (
          <p className={`${NOTE} mt-2`} data-testid="admin-directory-read-only">
            You can read the queue{reviewsOn ? " and reviews" : ""}{appeals ? " and appeals" : ""}. Only a platform admin or a super admin {appeals ? "publishes, rejects, restricts, lifts or decides an appeal" : "publishes, rejects, restricts or lifts"}, and never on their own listing{reviewsOn ? " or their own review" : ""}.
          </p>
        )}
      </div>
      {failed && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-sm text-equinesync-graphite/80" data-testid="admin-directory-failed">
          The queue could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button>
        </div>
      )}
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 overflow-hidden mb-6">
        {items.length === 0 && (
          <div className="p-8 text-center text-sm text-equinesync-graphite/70" data-testid="admin-directory-empty">No version is waiting for review.</div>
        )}
        {items.map((row) => {
          const own = Boolean(user?.id) && row.provider_user_id === user.id;
          const [, statusWords] = labelOf(VERSION_STATUS, row.status);
          return (
            <div key={row.id} className="border-b border-equinesync-graphite/5 last:border-b-0">
              <button type="button" onClick={() => choose(row)} aria-expanded={open === row.id} data-testid={`admin-directory-row-${row.id}`}
                className="w-full text-left px-4 py-3 hover:bg-equinesync-frost flex items-start justify-between gap-3 flex-wrap">
                <span className="min-w-0">
                  <span className="block text-sm text-equinesync-graphite font-medium break-words">
                    {valueWords(row.fields?.display_name?.value)} · version {row.number}
                  </span>
                  <span className="block text-sm text-equinesync-graphite/70 break-all">Provider account {row.provider_user_id} · listing {row.listing_id}</span>
                </span>
                <span className="text-sm text-equinesync-graphite/75">
                  {statusWords}{row.submitted_at ? ` since ${fmtDate(row.submitted_at)}` : ""}
                </span>
              </button>
              {open === row.id && (
                <div className="p-4 bg-equinesync-frost space-y-3" data-testid={`admin-directory-version-${row.id}`}>
                  <p className={NOTE}>The queue doesn't carry the provider's name or the listing's current state. Private fields are shown to you for review only.</p>
                  <Fields fields={row.fields} />
                  <button type="button" className="text-sm underline text-equinesync-graphite" onClick={() => { setListingId(row.listing_id || ""); setResult(null); setReviews(null); }}
                    data-testid={`admin-directory-use-listing-${row.id}`}>
                    Use this listing below
                  </button>
                  {decides && own && (
                    <p className={NOTE} data-testid="admin-directory-own">This is your own listing. Another platform admin or a super admin decides it.</p>
                  )}
                  {decides && !own && (
                    <form onSubmit={(event) => decide(event, row)} className="space-y-3 max-w-xl" data-testid="admin-directory-decision">
                      <div className="flex gap-2 flex-wrap">
                        {[["publish", "Publish"], ["reject", "Reject"]].map(([value, label]) => (
                          <button key={value} type="button" data-testid={`admin-directory-choose-${value}`} disabled={Boolean(working)}
                            onClick={() => setDecision((before) => ({ ...before, decision: value }))}
                            className={`px-3 py-1.5 rounded-lg text-sm border ${decision.decision === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-white text-equinesync-graphite border-equinesync-graphite/20"}`}>
                            {label}
                          </button>
                        ))}
                      </div>
                      <label className={LABEL}>Reason (the provider sees this)
                        <textarea className={FIELD} rows={2} maxLength={1000} value={decision.reason} disabled={Boolean(working)}
                          onChange={(event) => setDecision((before) => ({ ...before, reason: event.target.value }))} />
                      </label>
                      <button type="submit" className={BUTTON} disabled={!decision.decision || !decision.reason.trim() || Boolean(working)} data-testid="admin-directory-decision-save">
                        {working === "decision" ? "Saving..." : "Save"}
                      </button>
                    </form>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {/* Outside the row: a refused decision re-reads the queue, and the version it answered may have left it. */}
      {decisionNotice && <p className="mb-6 text-sm text-equinesync-graphite" role="status" data-testid="admin-directory-decision-notice">{noticeWords(decisionNotice, failed)}</p>}

      {held && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 space-y-3 mb-6" data-testid="admin-directory-held">
          <h3 className="text-[15px] text-equinesync-graphite font-medium">Held Reviews</h3>
          <p className={NOTE}>
            Reviews waiting for a decision, oldest first. Each was checked against a completed visit or a paid invoice when it
            was sent. Publishing shows its rating, its words and the month on the listing, never the writer's name or horse;
            rejecting shows nothing, and the writer sees your reason. Only moderators see who wrote a review. Nobody is notified.
          </p>
          {held.length === 0 && <p className={NOTE} data-testid="admin-directory-held-empty">No review is waiting for a decision.</p>}
          {held.map((row) => (
            <div key={row.id} className="rounded-lg border border-equinesync-graphite/15" data-testid={`admin-directory-held-${row.id}`}>
              <button type="button" onClick={() => chooseHeld(row)} aria-expanded={heldOpen === row.id} data-testid={`admin-directory-held-row-${row.id}`}
                className="w-full text-left p-3 hover:bg-equinesync-frost">
                <span className="block text-sm text-equinesync-graphite font-medium break-words">
                  {valueWords(row.listing_name)} · rating {row.rating} of 5{row.created_at ? ` · ${fmtDate(row.created_at)}` : ""}
                </span>
                <span className="block text-sm text-equinesync-graphite/75 break-all">
                  Written by {valueWords(row.author_name)} (account {row.author_user_id}){REVIEW_BASIS[row.basis] ? `, ${REVIEW_BASIS[row.basis]}` : ""}
                </span>
              </button>
              {heldOpen === row.id && (
                <div className="p-3 bg-equinesync-frost space-y-3" data-testid={`admin-directory-held-detail-${row.id}`}>
                  <p className="text-sm text-equinesync-graphite break-words whitespace-pre-wrap">{row.text || "No written comment."}</p>
                  {row.checked !== true && (
                    <p className={NOTE} data-testid={`admin-directory-held-unchecked-${row.id}`}>
                      Left before a review needed a completed visit or a paid invoice, so it can't be published. You can reject it.
                    </p>
                  )}
                  {decides && (
                    <form onSubmit={(event) => decideHeld(event, row)} className="space-y-3 max-w-xl" data-testid={`admin-directory-held-form-${row.id}`}>
                      <div className="flex gap-2">
                        {[["publish", "Publish"], ["reject", "Reject"]].filter(([value]) => value === "reject" || row.checked === true).map(([value, label]) => (
                          <button key={value} type="button" data-testid={`admin-directory-held-${value}`} disabled={Boolean(working)}
                            onClick={() => setHeldDecision((before) => ({ ...before, decision: value }))}
                            className={`px-3 py-1.5 rounded-lg text-sm border ${heldDecision.decision === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-equine-surface text-equinesync-graphite border-equinesync-graphite/20"}`}>
                            {label}
                          </button>
                        ))}
                      </div>
                      <label className={LABEL}>Reason (kept with the decision; the writer sees it)
                        <textarea className={FIELD} rows={2} maxLength={1000} value={heldDecision.reason} disabled={Boolean(working)}
                          onChange={(event) => setHeldDecision((before) => ({ ...before, reason: event.target.value }))} />
                      </label>
                      <button type="submit" className={BUTTON} disabled={!heldDecision.decision || !heldDecision.reason.trim() || Boolean(working)} data-testid="admin-directory-held-save">
                        {working === "held" ? "Saving..." : "Save"}
                      </button>
                    </form>
                  )}
                </div>
              )}
            </div>
          ))}
          {heldNotice && <p className="text-sm text-equinesync-graphite" role="status" data-testid="admin-directory-held-notice">{noticeWords(heldNotice, failed)}</p>}
        </div>
      )}

      {appeals && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 space-y-3 mb-6" data-testid="admin-directory-appeals">
          <h3 className="text-[15px] text-equinesync-graphite font-medium">Appeals</h3>
          <p className={NOTE}>
            Appeals waiting for a decision, oldest first. Each restriction, and each review that wasn't published, is appealed
            once, in writing. An appeal is decided by an admin other than the one who decided first, so you don't see appeals
            of your own decisions, your own listing or your own appeal. Lifting a restriction or publishing a review on appeal
            happens with your decision, and the first decision is kept as it was. The provider or the writer sees your decision
            and your reason. Nobody is notified.
          </p>
          {appeals.length === 0 && <p className={NOTE} data-testid="admin-directory-appeals-empty">No appeal is waiting for a decision.</p>}
          {appeals.map((row) => {
            const first = row.first && typeof row.first === "object" ? row.first : {};
            return (
              <div key={row.id} className="rounded-lg border border-equinesync-graphite/15" data-testid={`admin-directory-appeal-${row.id}`}>
                <button type="button" onClick={() => chooseAppeal(row)} aria-expanded={appealOpen === row.id} data-testid={`admin-directory-appeal-row-${row.id}`}
                  className="w-full text-left p-3 hover:bg-equinesync-frost">
                  <span className="block text-sm text-equinesync-graphite font-medium break-words">
                    {valueWords(row.listing_name)} · {row.kind === "restriction" ? "appeal of a restriction" : "appeal of a review that wasn't published"}{row.sent_at ? ` · sent ${fmtDate(row.sent_at)}` : ""}
                  </span>
                  <span className="block text-sm text-equinesync-graphite/75 break-all">
                    Sent by {valueWords(row.appellant_name)} (account {valueWords(row.appellant_user_id)}) · listing {row.listing_id}
                  </span>
                </button>
                {appealOpen === row.id && (
                  <div className="p-3 bg-equinesync-frost space-y-3" data-testid={`admin-directory-appeal-detail-${row.id}`}>
                    {row.kind === "restriction" ? (
                      <div className={NOTE} data-testid={`admin-directory-appeal-first-${row.id}`}>
                        <p>Restricted{first.at ? ` ${fmtDate(first.at)}` : ""}. Reason: {valueWords(first.reason)}</p>
                        <p>Notice the provider saw: {valueWords(first.notice)}</p>
                      </div>
                    ) : (
                      <div className={NOTE} data-testid={`admin-directory-appeal-first-${row.id}`}>
                        <p>The review: rating {row.review?.rating ?? "unknown"} of 5{monthWords(row.review?.month) ? ` · ${monthWords(row.review.month)}` : ""}</p>
                        <p className="text-equinesync-graphite break-words whitespace-pre-wrap">{row.review?.text || "No written comment."}</p>
                        <p>Not published{first.at ? ` ${fmtDate(first.at)}` : ""}. Reason: {valueWords(first.reason)}</p>
                      </div>
                    )}
                    <div>
                      <p className={NOTE}>The appeal:</p>
                      <p className="text-sm text-equinesync-graphite break-words whitespace-pre-wrap">{valueWords(row.text)}</p>
                    </div>
                    {decides && (
                      <form onSubmit={(event) => decideAppeal(event, row)} className="space-y-3 max-w-xl" data-testid={`admin-directory-appeal-form-${row.id}`}>
                        <div className="flex gap-2 flex-wrap">
                          {APPEAL_OUTCOMES[row.kind].map(([value, label]) => (
                            <button key={value} type="button" data-testid={`admin-directory-appeal-${value}`} disabled={Boolean(working)}
                              onClick={() => setAppealDecision((before) => ({ ...before, outcome: value }))}
                              className={`px-3 py-1.5 rounded-lg text-sm border ${appealDecision.outcome === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-equine-surface text-equinesync-graphite border-equinesync-graphite/20"}`}>
                              {label}
                            </button>
                          ))}
                        </div>
                        <label className={LABEL}>Reason (kept with the decision; the {row.kind === "restriction" ? "provider" : "writer"} sees it)
                          <textarea className={FIELD} rows={2} maxLength={1000} value={appealDecision.reason} disabled={Boolean(working)}
                            onChange={(event) => setAppealDecision((before) => ({ ...before, reason: event.target.value }))} />
                        </label>
                        <button type="submit" className={BUTTON} disabled={!appealDecision.outcome || !appealDecision.reason.trim() || Boolean(working)} data-testid="admin-directory-appeal-save">
                          {working === "appeal" ? "Saving..." : "Save"}
                        </button>
                      </form>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          {appealNotice && <p className="text-sm text-equinesync-graphite" role="status" data-testid="admin-directory-appeal-notice">{noticeWords(appealNotice, failed)}</p>}
        </div>
      )}

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 space-y-3" data-testid="admin-directory-listing-tools">
        <h3 className="text-[15px] text-equinesync-graphite font-medium">A listing</h3>
        <p className={NOTE} data-testid="admin-directory-where-ids">
          There is no list of every listing here. Each row in the queue above shows its listing id, but the queue holds only
          versions waiting for review, and a restricted listing is not in search, so no screen finds it again. To lift a
          restriction later you need its listing id: keep the one shown when you restrict it.
        </p>
        <label className={`${LABEL} max-w-md`}>Listing id
          <input className={FIELD} maxLength={64} value={listingId} disabled={Boolean(working)}
            onChange={(event) => { setListingId(event.target.value); setResult(null); setReviews(null); setToolNotice(null); }} />
        </label>
        <div className="flex gap-2 flex-wrap">
          {decides && [["restrict", "Restrict"], ["lift", "Lift a restriction"]].map(([value, label]) => (
            <button key={value} type="button" data-testid={`admin-directory-tool-${value}`} disabled={!target || Boolean(working)} onClick={() => pickTool(value)}
              className={`px-3 py-1.5 rounded-lg text-sm border disabled:opacity-50 ${tool.action === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-white text-equinesync-graphite border-equinesync-graphite/20"}`}>
              {label}
            </button>
          ))}
          {reviewsOn && (
            <button type="button" data-testid="admin-directory-tool-reviews" disabled={!target || Boolean(working)} onClick={readReviews}
              className="px-3 py-1.5 rounded-lg text-sm border bg-white text-equinesync-graphite border-equinesync-graphite/20 disabled:opacity-50">
              {working === "reviews" ? "Reading..." : "Read Reviews"}
            </button>
          )}
        </div>
        {decides && tool.action && (
          <form onSubmit={sendTool} className="space-y-3 max-w-xl" data-testid={`admin-directory-${tool.action}-form`}>
            <p className={NOTE}>
              {tool.action === "restrict"
                ? "Restricting takes the listing out of search at once. The provider sees your notice on their listing card, not your reason. Nobody is notified. The provider can appeal once, in writing, and another platform admin decides the appeal."
                : "Lifting puts the listing back to its state before the restriction. It returns to search only if it has a published version and the provider has not withdrawn it. The provider doesn't see this reason. An appeal of the restriction that is still waiting has nothing left to decide."}
            </p>
            <label className={LABEL}>{tool.action === "restrict" ? "Reason (the provider doesn't see this)" : "Why the restriction is lifted (the provider doesn't see this)"}
              <textarea className={FIELD} rows={2} maxLength={1000} value={tool.reason} disabled={Boolean(working)}
                onChange={(event) => setTool((before) => ({ ...before, reason: event.target.value }))} />
            </label>
            {tool.action === "restrict" && (
              <label className={LABEL}>Notice (the provider sees this on their listing card)
                <textarea className={FIELD} rows={2} maxLength={1000} value={tool.notice} disabled={Boolean(working)}
                  onChange={(event) => setTool((before) => ({ ...before, notice: event.target.value }))} />
              </label>
            )}
            <button type="submit" className={BUTTON} disabled={!toolReady || !target || Boolean(working)} data-testid="admin-directory-tool-save">
              {working === tool.action ? "Saving..." : tool.action === "restrict" ? "Restrict" : "Lift"}
            </button>
          </form>
        )}
        {toolNotice && <p className="text-sm text-equinesync-graphite" role="status" data-testid="admin-directory-tool-notice">{noticeWords(toolNotice, failed)}</p>}
        {result && (
          <div className="rounded-lg border border-equinesync-graphite/15 p-3 space-y-2" data-testid="admin-directory-listing-result">
            <p className="text-sm text-equinesync-graphite">
              Listing {result.id}{CATEGORY_LABEL[result.category] ? ` (${CATEGORY_LABEL[result.category]})` : ""}: {resultWords}{result.withdrawn ? "; withdrawn by the provider or the platform" : ""}
            </p>
            {result.state === "restricted" && (
              <p className={NOTE} data-testid="admin-directory-keep-id">
                Keep this listing id, {result.id}: no screen lists restricted listings, and you need it to lift the restriction.
              </p>
            )}
            {(result.restrictions || []).filter((row) => row && typeof row === "object").map((row, index) => (
              <div key={`${row.at}-${index}`} className={NOTE} data-testid={`admin-directory-restriction-${index}`}>
                {row.state === "active" ? "In force" : "Lifted"}{row.at ? ` since ${fmtDate(row.at)}` : ""} · reason: {valueWords(row.reason)} · notice: {valueWords(row.notice)}
                {row.state !== "active" && row.lift_reason ? ` · lifted ${row.lifted_at ? fmtDate(row.lifted_at) : ""}: ${row.lift_reason}` : ""}
              </div>
            ))}
          </div>
        )}
        {reviews && (
          <div className="space-y-2" data-testid="admin-directory-reviews">
            <p className={NOTE}>Every review of listing {reviews.listingId}, newest first, with where each stands. Only a published one shows on the listing.</p>
            {reviews.items.length === 0 && <p className={NOTE} data-testid="admin-directory-reviews-empty">No reviews of this listing.</p>}
            {reviews.items.map((row) => {
              const [, words] = labelOf(REVIEW_STATUS, row.status);
              return (
                <div key={row.id} className="rounded-lg border border-equinesync-graphite/15 p-3" data-testid={`admin-directory-review-${row.id}`}>
                  <p className="text-sm text-equinesync-graphite">{words} · rating {row.rating} of 5 · author account {row.author_user_id}{row.created_at ? ` · ${fmtDate(row.created_at)}` : ""}</p>
                  <p className="text-sm text-equinesync-graphite break-words whitespace-pre-wrap mt-1">{row.text || "No written comment."}</p>
                  {row.superseded_by && <p className={`${NOTE} mt-1`}>Superseded by a later review from the same author.</p>}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
