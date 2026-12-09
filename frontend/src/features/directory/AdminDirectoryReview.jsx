/**
 * AdminDirectoryReview — the provider directory's platform review (FF-27-R003, R005, R011), a section of
 * AdminCredentials (/admin/portal/credentials, the same reader roles as the directory queue).
 *
 * The server decides what is allowed (routes/provider_directory.py): super_admin, platform_admin and support_admin
 * read the queue and a listing's held reviews; only super_admin and platform_admin publish, reject, restrict and
 * lift, never on their own listing, and each of those needs a fresh step-up (AdminLayout opens the code box and the
 * reviewer sends again, so this keeps what was typed). Every route answers 404 while PROVIDER_FEATURES omits
 * `directory`, and the section stays away until the queue has answered. No route notifies anyone.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { ADMIN, CATEGORY_LABEL, FIELDS, LISTING_STATE, REVIEW_STATUS, VERSION_STATUS, labelOf, refusal, switchedOff, valueWords } from "./directoryShared";

// core/provider_directory.py DECIDER_ROLES (founder Q24-1, 15 Nov 2026: "platform only").
const DECIDER_ROLES = ["super_admin", "platform_admin"];
const FIELD = "w-full rounded-lg border border-equinesync-graphite/20 bg-white px-3 py-2 text-[13px] text-equinesync-graphite";
const LABEL = "block text-[12px] text-equinesync-graphite/70";
const NOTE = "text-[12.5px] text-equinesync-graphite/75";
const BUTTON = "px-4 py-2 rounded-lg text-[13px] bg-equinesync-graphite text-equinesync-frost disabled:opacity-50";
const STEP_UP = (verb) => `Enter your authenticator code in the box that opened, then press ${verb} again. Nothing was saved yet.`;
const EMPTY_DECISION = { decision: null, reason: "" };
const EMPTY_TOOL = { action: null, reason: "", notice: "" };

function Fields({ fields }) {
  const shown = FIELDS.filter((field) => fields && fields[field.name] && typeof fields[field.name] === "object");
  return (
    <dl className="grid gap-1">
      {shown.map((field) => (
        <div key={field.name} className="text-[13px] text-equinesync-graphite break-words">
          <dt className="inline text-equinesync-graphite/70">{field.label}: </dt>
          <dd className="inline">{valueWords(fields[field.name].value)}</dd>
          <span className="text-equinesync-graphite/70"> ({fields[field.name].public ? "public: shown in search once published" : "private: never shown in search"})</span>
        </div>
      ))}
    </dl>
  );
}

export default function AdminDirectoryReview() {
  const { user } = useAuth() || {};
  const decides = DECIDER_ROLES.includes(user?.platform_role);
  const [items, setItems] = useState(null);
  const [available, setAvailable] = useState(false);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(null);
  const [decision, setDecision] = useState(EMPTY_DECISION);
  const [decisionNotice, setDecisionNotice] = useState(null);
  const [listingId, setListingId] = useState("");
  const [tool, setTool] = useState(EMPTY_TOOL);
  const [toolNotice, setToolNotice] = useState(null);
  const [result, setResult] = useState(null);
  const [reviews, setReviews] = useState(null);
  const [working, setWorking] = useState(null);
  const loaded = useRef(false);   // the section shows only after the queue has answered once
  const busy = useRef(false);     // one write at a time, even between two taps in the same frame
  const { capture, requestConfig } = useOperationalContext(() => {
    setItems(null); setAvailable(false); loaded.current = false; busy.current = false; setWorking(null);
  });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(`${ADMIN}/queue`, requestConfig);
      if (!current()) return;
      if (!Array.isArray(data?.items)) { if (loaded.current) setFailed(true); return; }   // not this route's answer
      loaded.current = true;
      setItems(data.items); setAvailable(true); setFailed(false);
    } catch (error) {
      if (!current()) return;
      if (switchedOff(error)) { loaded.current = false; setAvailable(false); return; }
      if (loaded.current) setFailed(true);   // a failed first read says nothing about the switch: the section stays away
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const hideIfOff = (error) => {
    if (!switchedOff(error)) return false;
    loaded.current = false; setAvailable(false);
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
      } else if (hideIfOff(error)) {
        return;
      } else if (status === 409 || status === 404) {
        // It changed since it was shown: what was typed answered the old version, so it goes and the queue is read again.
        setDecision(EMPTY_DECISION);
        setDecisionNotice(`${refusal(error, "This version changed.")} The queue was read again.`);
        await load();
      } else {
        setDecisionNotice(refusal(error, "The decision could not be saved."));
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
      } else if (hideIfOff(error)) {
        return;
      } else if (status === 409) {
        // The listing changed: what was typed answered the old listing, so it goes and the queue is read again.
        setTool(EMPTY_TOOL);
        setToolNotice(`${refusal(error, "This listing changed.")} Nothing was changed; the queue was read again.`);
        await load();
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
      if (!Array.isArray(data?.items)) { setToolNotice("The held reviews could not be read."); return; }
      setReviews({ listingId: target, items: data.items });
    } catch (error) {
      if (!current()) return;
      // The reviews routes need `directory_reviews` as well; the queue answering says only that `directory` is on.
      if (switchedOff(error)) setToolNotice("Held reviews aren't switched on in this environment.");
      else setToolNotice(refusal(error, "The held reviews could not be read."));
    } finally {
      if (current()) { busy.current = false; setWorking(null); }
    }
  };

  if (!available || !items) return null;
  const toolReady = tool.action === "restrict" ? tool.reason.trim() && tool.notice.trim() : tool.reason.trim();
  const resultWords = result ? labelOf(LISTING_STATE, result.state)[1] : null;

  return (
    <section className="mt-10" data-testid="admin-directory">
      <div className="mb-4">
        <h2 className="font-display text-xl text-equinesync-graphite">Provider directory listings</h2>
        <p className="text-[13px] text-equinesync-graphite/65 mt-1 max-w-2xl">
          Versions providers sent for review, oldest first. Publishing puts the version's public fields in search; rejecting
          changes nothing in search. Either way the provider sees the decision and your reason on their listing card.
          Nobody is notified.
        </p>
        {!decides && (
          <p className={`${NOTE} mt-2`} data-testid="admin-directory-read-only">
            You can read the queue and held reviews. Only a platform admin or a super admin publishes, rejects, restricts or lifts, and never on their own listing.
          </p>
        )}
      </div>
      {failed && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-white p-4 text-[13px] text-equinesync-graphite/80" data-testid="admin-directory-failed">
          The queue could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button>
        </div>
      )}
      <div className="bg-white rounded-xl border border-equinesync-graphite/10 overflow-hidden mb-6">
        {items.length === 0 && (
          <div className="p-8 text-center text-[13px] text-equinesync-graphite/70" data-testid="admin-directory-empty">No version is waiting for review.</div>
        )}
        {items.map((row) => {
          const own = Boolean(user?.id) && row.provider_user_id === user.id;
          const [, statusWords] = labelOf(VERSION_STATUS, row.status);
          return (
            <div key={row.id} className="border-b border-equinesync-graphite/5 last:border-b-0">
              <button type="button" onClick={() => choose(row)} aria-expanded={open === row.id} data-testid={`admin-directory-row-${row.id}`}
                className="w-full text-left px-4 py-3 hover:bg-equinesync-frost flex items-start justify-between gap-3 flex-wrap">
                <span className="min-w-0">
                  <span className="block text-[13px] text-equinesync-graphite font-medium break-words">
                    {valueWords(row.fields?.display_name?.value)} · version {row.number}
                  </span>
                  <span className="block text-[11.5px] text-equinesync-graphite/70 break-all">Provider account {row.provider_user_id} · listing {row.listing_id}</span>
                </span>
                <span className="text-[12px] text-equinesync-graphite/75">
                  {statusWords}{row.submitted_at ? ` since ${fmtDate(row.submitted_at)}` : ""}
                </span>
              </button>
              {open === row.id && (
                <div className="p-4 bg-equinesync-frost space-y-3" data-testid={`admin-directory-version-${row.id}`}>
                  <p className={NOTE}>The queue doesn't carry the provider's name or the listing's current state. Private fields are shown to you for review only.</p>
                  <Fields fields={row.fields} />
                  <button type="button" className="text-[12.5px] underline text-equinesync-graphite" onClick={() => { setListingId(row.listing_id || ""); setResult(null); setReviews(null); }}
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
                            className={`px-3 py-1.5 rounded-lg text-[12.5px] border ${decision.decision === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-white text-equinesync-graphite border-equinesync-graphite/20"}`}>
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
                  {decisionNotice && <p className="text-[12.5px] text-equinesync-graphite" role="status" data-testid="admin-directory-decision-notice">{decisionNotice}</p>}
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="bg-white rounded-xl border border-equinesync-graphite/10 p-4 space-y-3" data-testid="admin-directory-listing-tools">
        <h3 className="text-[14px] text-equinesync-graphite font-medium">A listing</h3>
        <p className={NOTE}>There is no list of every listing here: use a listing id from the queue above.</p>
        <label className={`${LABEL} max-w-md`}>Listing id
          <input className={FIELD} maxLength={64} value={listingId} disabled={Boolean(working)}
            onChange={(event) => { setListingId(event.target.value); setResult(null); setReviews(null); setToolNotice(null); }} />
        </label>
        <div className="flex gap-2 flex-wrap">
          {decides && [["restrict", "Restrict"], ["lift", "Lift a restriction"]].map(([value, label]) => (
            <button key={value} type="button" data-testid={`admin-directory-tool-${value}`} disabled={!target || Boolean(working)} onClick={() => pickTool(value)}
              className={`px-3 py-1.5 rounded-lg text-[12.5px] border disabled:opacity-50 ${tool.action === value ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite" : "bg-white text-equinesync-graphite border-equinesync-graphite/20"}`}>
              {label}
            </button>
          ))}
          <button type="button" data-testid="admin-directory-tool-reviews" disabled={!target || Boolean(working)} onClick={readReviews}
            className="px-3 py-1.5 rounded-lg text-[12.5px] border bg-white text-equinesync-graphite border-equinesync-graphite/20 disabled:opacity-50">
            {working === "reviews" ? "Reading..." : "Read held reviews"}
          </button>
        </div>
        {decides && tool.action && (
          <form onSubmit={sendTool} className="space-y-3 max-w-xl" data-testid={`admin-directory-${tool.action}-form`}>
            <p className={NOTE}>
              {tool.action === "restrict"
                ? "Restricting takes the listing out of search at once. The provider sees your notice on their listing card, not your reason. Nobody is notified, and there is no appeal step."
                : "Lifting puts the listing back to its state before the restriction. It returns to search only if it has a published version and the provider has not withdrawn it. The provider doesn't see this reason."}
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
            <button type="submit" className={BUTTON} disabled={!toolReady || Boolean(working)} data-testid="admin-directory-tool-save">
              {working === tool.action ? "Saving..." : tool.action === "restrict" ? "Restrict" : "Lift"}
            </button>
          </form>
        )}
        {toolNotice && <p className="text-[12.5px] text-equinesync-graphite" role="status" data-testid="admin-directory-tool-notice">{toolNotice}</p>}
        {result && (
          <div className="rounded-lg border border-equinesync-graphite/15 p-3 space-y-2" data-testid="admin-directory-listing-result">
            <p className="text-[13px] text-equinesync-graphite">
              Listing {result.id}{CATEGORY_LABEL[result.category] ? ` (${CATEGORY_LABEL[result.category]})` : ""}: {resultWords}{result.withdrawn ? "; withdrawn by the provider or the platform" : ""}
            </p>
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
            <p className={NOTE}>Held reviews of listing {reviews.listingId}, newest first. They are not published: not shown in search or to the provider.</p>
            {reviews.items.length === 0 && <p className={NOTE} data-testid="admin-directory-reviews-empty">No reviews of this listing.</p>}
            {reviews.items.map((row) => {
              const [, words] = labelOf(REVIEW_STATUS, row.status);
              return (
                <div key={row.id} className="rounded-lg border border-equinesync-graphite/15 p-3" data-testid={`admin-directory-review-${row.id}`}>
                  <p className="text-[13px] text-equinesync-graphite">{words} · rating {row.rating} of 5 · author account {row.author_user_id}{row.created_at ? ` · ${fmtDate(row.created_at)}` : ""}</p>
                  <p className="text-[13px] text-equinesync-graphite break-words whitespace-pre-wrap mt-1">{row.text || "No written comment."}</p>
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
