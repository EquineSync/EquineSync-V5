import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useRef, useState } from "react";
import PrivacyNudge from "./PrivacyNudge";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";
import { Link, useInRouterContext } from "react-router-dom";

// FF-07-R009: the ledger view opens in the app, signed in. Outside a router (a component test) it's a plain link.
function InAppLink({ to, ...rest }) {
  return useInRouterContext() ? <Link to={to} {...rest} /> : <a href={to} {...rest} />;
}

// FD-2026-09-09-27 / FD-2026-09-09-28 — who may read this horse's ledger.
// The owner, the assigned trainer, or a barn owner/manager grants providers
// and, when the horse is listed, prospective trainers, facilities, buyers,
// and lessees; the grantor may redact owner identity, billing identity, and
// emergency contacts, never the horse's care, farrier, vet, injury, daily-
// check, or alert records. The owner may end any access at any time; ending
// access is not retroactive. Removing a barn owner, manager, or trainer is a
// reasoned request that the owner finalises by approving the transfer of
// care. The backend (routes/horse_ledger_grants.py) enforces every rule;
// this panel only shows what the caller may see and hides itself on 403.

const STATUS_TONE = { active: "success", pending: "warning", revoked: "neutral", expired: "neutral" };
const REMOVAL_TONE = {
  pending_owner_approval: "warning", blocked_account_standing: "critical", approving: "warning", approved: "success", cancelled: "neutral", undone: "neutral",
};
const LISTING_LABEL = {
  not_listed: "Not listed", for_sale: "For sale", for_lease: "For lease", for_sale_or_lease: "For sale or lease",
};
const OVERSIGHT_ROLES = new Set(["owner", "admin", "barn_manager"]);
const endOfDayIso = (dateValue) => (dateValue ? new Date(`${dateValue}T23:59:59`).toISOString() : null);
const nice = (s) => (s || "").replace(/_/g, " ");
const EMPTY_GRANT = { category: "provider", target: "", redactions: [], ends_at: "", note: "", purpose: "" };
// The editor's whole form when nothing is typed, keys in the order the panel builds it below: once a share is recorded
// the editor opens on this, and it is what "nothing to keep" is measured against.
const EMPTY_EDITOR_FORM = { grant: EMPTY_GRANT, revokeFor: null, revokeReason: "", extendFor: null, extendTo: "",
  removal: { target_user_id: "", reason: "", successor_user_id: "" }, approveFor: null, successor: "", listing: "" };
const EMPTY_REMOVAL = EMPTY_EDITOR_FORM.removal;
const grantTyped = (grant) => JSON.stringify({ ...EMPTY_GRANT, ...grant }) !== JSON.stringify(EMPTY_GRANT);
const othersTyped = (saved) => Boolean(saved.revokeFor || saved.revokeReason || saved.extendFor || saved.extendTo
  || Object.values(saved.removal || {}).some(Boolean) || saved.approveFor || saved.successor || saved.listing);
// FF-07-R009: the fields of the panel's one copy that each recorded action sent, and clears once it is recorded. An
// action keeps the copy only while something else in it is still typed; otherwise the copy is completed, so nothing it
// sent (an ended share's reason, say) comes back after a reload. "Finish Transfer of Care" may be for another row than
// the approval form that is open, and then sent nothing of the form.
const SENT_FIELDS = { create: ["grant"], revoke: ["revokeFor", "revokeReason"], extend: ["extendFor", "extendTo"],
  listing: ["listing"], request_removal: ["removal"], approve_removal: ["approveFor", "successor"] };
const typedBesides = (form, action, result) => {
  const sentForm = action !== "approve_removal" || (result?.removal?.id || form.approveFor) === form.approveFor;
  const rest = { ...EMPTY_EDITOR_FORM, ...form };
  for (const field of sentForm ? SENT_FIELDS[action] || [] : []) rest[field] = EMPTY_EDITOR_FORM[field];
  return grantTyped(rest.grant) || othersTyped(rest);
};
const detailText = (detail, fallback) => (typeof detail === "string" ? detail : detail?.message || fallback);
const SECTION_LABEL = {
  medications: "Medications", vet_records: "Vet records", injuries: "Injuries", wellness: "Wellness",
  farrier_history: "Farrier", provider_visit_notes: "Provider visit notes", daily_checks: "Daily checks",
  alerts: "Open alerts", equipment: "Equipment", service_providers: "Service providers",
};

// FF-07-R003: what granting would issue, shown before it is issued. The
// server composes the exact view and versions it; "Share With [recipient]" sends that
// version, and the server refuses (409) if anything changed since.
function ShareReview({ review, muted, text }) {
  const sections = review.projection?.sections || {};
  return (
    <div className="space-y-2 text-sm" data-testid="ledger-share-review">
      <div className={text}>
        {!review.recipient?.has_account
          ? `${review.recipient?.email} (no account yet)`
          : review.recipient.full_name
            ? `${review.recipient.full_name} (${nice(review.recipient.role)})`
            : review.recipient.email || review.recipient.user_id}
        {" · "}{review.category_label}
      </div>
      {!review.recipient?.has_account && <div className={muted}>{review.recipient?.note}</div>}
      <div className={muted} data-testid="ledger-share-review-purpose">For: {review.purpose}</div>
      <div className={muted} data-testid="ledger-share-review-duration">
        {review.ends_at ? `Until ${fmtDate(review.ends_at)}` : "Open-ended: no end date. It lasts until you end it."}
      </div>
      <div className={muted} data-testid="ledger-share-review-hidden">
        {review.redacted_fields?.length ? `Hidden from them: ${review.redacted_fields.map(nice).join(", ")}.`
          : Object.values(sections).some((s) => s?.owner_only) ? "Nothing else hidden." : "Nothing hidden."}
      </div>
      <ul className={`${muted} list-disc pl-5`} data-testid="ledger-share-review-sections">
        {Object.entries(sections).map(([key, s]) => (
          <li key={key}>{SECTION_LABEL[key] || nice(key)}: {s.owner_only
            ? "not included (only a share from the horse's owner, or a minor owner's guardian who can share for them, includes them)"
            : `${s.shown}${s.truncated ? ` shown (the most recent ${s.cap})` : ""}`}</li>
        ))}
      </ul>
      <ul className={`${muted} list-disc pl-5`} data-testid="ledger-share-review-limitations">
        {(review.limitations || []).map((l) => <li key={l}>{l}</li>)}
      </ul>
      <div className={muted}>Reviewed {fmtDate(review.generated_at)}.</div>
    </div>
  );
}

// FF-07-R009 with the lead's L1 (22 Nov): the reviewed share is "Share Passport", and its last button names the person
// it is for (founder 13a). ``startShare`` opens it for someone who can share (a Share Passport link): it is a value
// that changes each time the link is followed (the navigation's key), so following it again reopens a closed form.
// ``onCanShare`` tells the page whether this person can, from the first render (no until a read says yes).
// ``onShareTarget`` tells it when there is something for the link to land on (``#share-passport``), and what: "share"
// once it opens, or what the panel says instead: "refused", "failed" (a first read that failed; Try Again may still
// open the share) or "panel" (someone who can't share, told sharing isn't available to them); false while nothing is
// there. ``shareOpened``: the share already opened for this link, so a new panel (one remounted after a handover)
// doesn't open it again. ``showFailure``: a first read that failed for another
// reason says so.
const recipientName = (recipient) => (!recipient?.has_account ? recipient?.email
  : recipient.full_name || recipient.email || recipient.user_id) || "them";

export default function HorseLedgerAccessPanel({ horseId, showUnavailable = false, showFailure = showUnavailable,
                                                 startShare = false, shareOpened = false, onCanShare, onShareTarget }) {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [forbidden, setForbidden] = useState(false);
  const [failed, setFailed] = useState(false);   // a first read that failed for another reason, where the page asked to be told
  const shown = useRef(false);                     // a list is on screen: a later failed re-read says so in a toast, as before
  const [showForm, setShowForm] = useState(false);
  const [form, setFormState] = useState(EMPTY_GRANT);
  // The review is never part of the saved draft: it holds the horse's records.
  const [review, setReview] = useState(null);
  const setForm = (next) => { setFormState(next); setReview(null); };
  const [saving, setSaving] = useState(false);
  const [revokeFor, setRevokeFor] = useState(null);
  const [revokeReason, setRevokeReason] = useState("");
  // Providers 5a: the owner side moves a provider's end date later, in place (the grant's can_extend says when).
  const [extendFor, setExtendFor] = useState(null);
  const [extendTo, setExtendTo] = useState("");
  // The lead (11 Nov 2026): the person extending confirms what the review showed for this grant, with the new end.
  const [extendReview, setExtendReview] = useState(null);
  const [openHistory, setOpenHistory] = useState(null);
  // Providers 5b: a provider's open request for more time. Approving is the extension above; declining may say why.
  const [asks, setAsks] = useState([]);
  const [declineFor, setDeclineFor] = useState(null);
  const [declineWords, setDeclineWords] = useState("");
  const [showRemoval, setShowRemoval] = useState(false);
  const [removal, setRemoval] = useState({ target_user_id: "", reason: "", successor_user_id: "" });
  const [approveFor, setApproveFor] = useState(null);
  const [successor, setSuccessor] = useState("");
  // FF-07-R006: the impact of approving, and which access the removed person gave ends with it.
  const [impact, setImpact] = useState(null);
  const [endGrants, setEndGrants] = useState([]);
  // The impact is read whenever an approval form is open without it (a restored
  // draft included); a late answer for another request is ignored.
  useEffect(() => {
    if (!approveFor) return undefined;
    let active = true;
    api.get(`/horses/${horseId}/custodian-removals/${approveFor}/impact`, editor.requestConfig)
      .then((r) => { if (active && r.data?.removal_id === approveFor) setImpact(r.data); })
      .catch((err) => { if (active) toast.error(detailText(err?.response?.data?.detail, "Could not load what approving would do.")); });
    return () => { active = false; };
    // The request config is stable for this editor; the form identity is the trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [approveFor, horseId]);

  const [listing, setListingDraft] = useState("");
  // The other forms as the panel has them now: a share settles renders after it was pressed, and a row opened meanwhile
  // must not be closed by the form the share was pressed in.
  const others = useRef({});
  others.current = { grant: form, revokeFor, revokeReason, extendFor, extendTo, removal, approveFor, successor, listing };
  // Someone who only reads this list has no draft to keep, so the recovery check never runs for them and can't show as a fault.
  const editor = useCareEditor({ name: "access_ledger", subjectId: horseId, enabled: data?.people_shown === true,
    form: { grant: form, revokeFor, revokeReason, extendFor, extendTo, removal, approveFor, successor, listing },
    setForm: saved => { setForm({ ...EMPTY_GRANT, ...(saved.grant || {}) }); setRevokeFor(saved.revokeFor || null); setRevokeReason(saved.revokeReason || ""); setExtendFor(saved.extendFor || null); setExtendTo(saved.extendTo || ""); setRemoval(saved.removal || { target_user_id: "", reason: "", successor_user_id: "" }); setApproveFor(saved.approveFor || null); setSuccessor(saved.successor || ""); setListingDraft(saved.listing || ""); setShowRemoval(Boolean(saved.removal?.reason)); },
    emptyForm: EMPTY_EDITOR_FORM,
    // The panel keeps one copy for its share, end, extend and removal forms, so a recorded action clears only the form
    // it sent and the copy still holds what is typed in the others (FF-39-R001). FF-07-R009: any recorded action (a
    // share, End Access, an extension, the listing, a removal step) leaves no copy at all when nothing else is typed, so
    // nothing refills a form and no kept copy can send it again (typedBesides).
    holdsInput: saved => grantTyped(saved.grant) || othersTyped(saved),
    retainOnSuccess: (result, action) => typedBesides(others.current, action, result),
    label: "Horse ledger access", onRestore: () => setShowForm(true), onSuccess: (result, action) => {
      if (action === "create") { setForm(EMPTY_GRANT); setShowForm(false); }
      if (action === "revoke") { setRevokeFor(null); setRevokeReason(""); }
      if (action === "extend") { setExtendFor(null); setExtendTo(""); setExtendReview(null); }
      if (action === "listing") setListingDraft("");
      if (action === "request_removal") { setRemoval(EMPTY_REMOVAL); setShowRemoval(false); }
      // "Finish Transfer of Care" sends this for its own row, which may not be the row whose form is open.
      const open = others.current.approveFor;
      if (action === "approve_removal" && (result?.removal?.id || open) === open) { setApproveFor(null); setSuccessor(""); setImpact(null); setEndGrants([]); }
      return load();
    }, onLock: () => { setData(null); setForbidden(true); } });
  const read = editor.read;
  // FF-07-R009: a re-read that failed leaves the list on screen as it was, but whether this person may still share is
  // no longer known, so the page is told no until a read says yes.
  const [readStale, setReadStale] = useState(false);
  const load = useCallback(() => {
    return read(`/horses/${horseId}/ledger-access`)
      .then((r) => { shown.current = true; setData(r.data); setForbidden(false); setFailed(false); setReadStale(false); })
      .catch((e) => {
        if (e?.response?.status === 403 || e?.response?.status === 404) setForbidden(true);
        else if (showFailure && !shown.current) setFailed(true);
        else { setReadStale(true); toast.error(e?.response?.data?.detail || "Could not load ledger access."); }
      });
  }, [horseId, read, showFailure]);

  useEffect(() => { load(); }, [load]);
  // Only where the server offers extending (the owner side, switch on): the requests route says 404 to anyone else.
  const mayExtend = Boolean(data?.items?.some((g) => g.can_extend));
  useEffect(() => {
    if (!mayExtend) { setAsks([]); return undefined; }
    let active = true;   // a read that finishes after a newer one never overwrites it
    read(`/horses/${horseId}/access-requests`)
      .then((r) => { if (active) setAsks(r.data?.items || []); })
      .catch(() => { if (active) setAsks([]); });
    return () => { active = false; };
  }, [data, mayExtend, horseId, read]);
  // Who may share is who gets the Share Passport button below (an owner-side reader who sees people); a refused read
  // can't. The page's own Share Passport link opens it only for them.
  const canShare = !forbidden && Boolean(data?.viewer_role) && data?.people_shown !== false;   // a later refusal ends it
  useEffect(() => { onCanShare?.(canShare && !readStale); }, [canShare, readStale, onCanShare]);
  useEffect(() => { if (startShare && canShare && !shareOpened) setShowForm(true); }, [startShare, canShare, shareOpened]);
  const shareAnchor = startShare ? "share-passport" : undefined;
  // What a Share Passport link has to land on, and what it is: the share open, a refusal, a failed read (Try Again
  // may still open the share), or the panel itself for someone who can't share. false: nothing yet.
  const shareTarget = !startShare ? false : (failed && showFailure && !data) ? "failed"
    : (forbidden && showUnavailable) ? "refused"
    : (!forbidden && data && showForm) ? "share"
    : (!forbidden && data && !canShare) ? "panel" : false;
  useEffect(() => { onShareTarget?.(shareTarget); }, [shareTarget, onShareTarget]);

  if (failed && showFailure && !data) {
    return (
      <p id={shareAnchor} className="text-sm text-equine-inkMuted" data-testid="horse-ledger-access-failed">
        This horse&apos;s ledger access couldn&apos;t be loaded.{" "}
        <button type="button" className="underline min-h-[44px]" onClick={() => { setFailed(false); load(); }}>Try Again</button>
      </p>
    );
  }
  if (forbidden && showUnavailable) {
    return <p id={shareAnchor} className="text-sm text-equine-inkMuted" data-testid="horse-ledger-access-unavailable">This horse&apos;s ledger access isn&apos;t available to you.</p>;
  }
  if (forbidden || !data) return null;

  // The panel only ever renders on light surfaces (the HorseProfile card, OwnerCareLedger), so it has one look.
  // A "dark" tone, the default every caller used, drew the field's typed value in silver (#666674), the same colour as
  // its placeholder; it was removed after the colour-rule sweep.
  const text = "text-equine-ink";
  const muted = "text-equine-inkMuted";
  const rowFrame = "rounded-lg border border-equine-hairline bg-equine-soft/55 p-4";
  const input = "w-full bg-white border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted outline-none focus:border-equine-lilac";
  const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/30 bg-equine-inkMuted/10 hover:bg-equine-inkMuted/20 hover:text-equine-ink px-4 py-2 rounded disabled:opacity-50";

  const viewerRole = data.viewer_role;
  const isOwner = !!data.owner_controls;
  // FF-07-R001 (C27): a reader who does not act sees what access exists, not who holds it, and acts on nothing.
  const peopleShown = data.people_shown !== false;
  const canSetListing = isOwner || viewerRole === "admin" || viewerRole === "barn_manager";
  // The server says whether this reader gave the grant (granted_by_me); the list carries no account ids (lead, 11 Nov).
  const canRevoke = (grant) => peopleShown && (OVERSIGHT_ROLES.has(viewerRole) || grant.granted_by_me === true);
  const items = data.items || [];
  const live = items.filter((g) => g.status === "active" || g.status === "pending");
  // The lead, 10 Nov 2026: access held after the horse changed owners, and why it waits.
  const held = items.filter((g) => g.status === "held_for_new_owner_review");
  const past = items.filter((g) => g.status === "revoked" || g.status === "expired");
  const removals = data.custodian_removals || [];
  const openRemovals = removals.filter((r) => r.status === "pending_owner_approval" || r.status === "blocked_account_standing" || r.status === "approving");
  const closedRemovals = removals.filter((r) => r.status === "approved" || r.status === "cancelled" || r.status === "undone");
  // Founder, 8 Nov (item 2): the owner may undo an approved removal. Only that person's block lifts; the transfer of care stays.
  const canUndo = isOwner && peopleShown && data.removal_undo === true;
  // An undo cut short after its claim: the request says undone, the person is still listed, and no other removal of
  // theirs keeps them there. Undoing again finishes it, as "Finish Transfer of Care" does for an approval.
  const undoUnfinished = (row) => row.status === "undone" && (data.removed_custodian_user_ids || []).includes(row.target_user_id)
    && !removals.some((r) => r.id !== row.id && r.target_user_id === row.target_user_id && (r.status === "approved" || r.status === "approving"));
  const candidates = data.custodian_candidates;
  const PeoplePick = ({ value, onChange, people, placeholder, testid, optional }) => (candidates ? (
    <select disabled={editor.busy || editor.pending || editor.locked} value={value} onChange={(e) => onChange(e.target.value)} className={input} data-testid={testid}>
      <option value="">{placeholder}{optional ? " (optional)" : ""}</option>
      {(people || []).map((p) => <option key={p.id} value={p.id}>{p.full_name || p.id} ({nice(p.role)})</option>)}
    </select>
  ) : (
    <input disabled={editor.busy || editor.pending || editor.locked} value={value} onChange={(e) => onChange(e.target.value)} placeholder={`${placeholder} (user id)`} className={input} data-testid={testid} />
  ));
  const categories = data.categories || [];
  const chosen = categories.find((c) => c.key === form.category);

  const run = async (fn, okMessage) => {
    if (editor.disabled) return false;
    setSaving(true);
    try {
      if (!await fn()) return false;
      if (okMessage) toast.success(okMessage);
      await load();
      return true;
    } catch (err) {
      toast.error(err?.response?.data?.detail || "That did not work.");
      return false;
    } finally {
      setSaving(false);
    }
  };

  // Providers 5c: with provider_identity_shown on, a provider grant can't hide the owner (the server says which hides it
  // may carry), so a box ticked under another category is never sent for a provider.
  const hideOptions = (data?.redactions || []).filter(
    (r) => form.category !== "provider" || r.hideable_from_providers !== false);
  const hideKeys = hideOptions.map((r) => r.key);

  const grantBody = () => {
    const target = form.target.trim();
    const body = { category: form.category, redactions: form.redactions.filter((k) => hideKeys.includes(k)),
                   note: form.note || null,
                   ends_at: endOfDayIso(form.ends_at), purpose: form.purpose.trim() };
    if (target.includes("@")) body.email = target; else body.user_id = target;
    return body;
  };

  const submitReview = async (e) => {
    e.preventDefault();
    if (!form.target.trim()) { toast.error("Enter the person's email or user id."); return; }
    if (form.purpose.trim().length < 3) { toast.error("Say what this access is for."); return; }
    setSaving(true);
    try {
      const r = await api.post(`/horses/${horseId}/ledger-access/review`, grantBody(), editor.requestConfig);
      setReview(r.data);
    } catch (err) {
      toast.error(detailText(err?.response?.data?.detail, "Could not prepare the review."));
    } finally {
      setSaving(false);
    }
  };

  const submitGrant = async () => {
    if (!review) return;
    await run(async () => {
      const r = await editor.execute("create", { ...grantBody(), projection_version: review.projection_version });
      if (!r) { setReview(null); return null; }
      toast.success(r.data?.status === "pending"
        ? "Grant recorded; it activates when that email creates an account."
        : "Ledger access granted.");
      return r;
    });
  };

  const submitRevoke = async (grant) => {
    if (revokeReason.trim().length < 3) { toast.error("Give a short reason."); return; }
    await run(() => editor.execute("revoke", { grant_id: grant.id, reason: revokeReason.trim() }),
      "Access ended. Nothing they already hold is removed.");
  };

  const reviewExtend = async (grant) => {
    if (!extendTo) { toast.error("Choose the new end date."); return; }
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/ledger-access/${encodeURIComponent(grant.id)}/extension`,
        { ...editor.requestConfig, params: { ends_at: endOfDayIso(extendTo) } });
      setExtendReview(data);
    } catch (error) {
      toast.error(detailText(error?.response?.data?.detail, "That extension can't be shown. Try again."));
    }
  };
  const submitExtend = async (grant) => {
    if (!extendReview) return;
    await run(() => editor.execute("extend", { grant_id: grant.id, ends_at: extendReview.ends_at, confirmed: true }),
      `Access extended until ${fmtDate(extendReview.ends_at)}. Nothing else about it changed.`);
  };
  // The day after the current end date, as a date input wants it: the new end must be later.
  // In the owner's own day, as the end was chosen (endOfDayIso) and as fmtDate shows it: never UTC's day.
  // Providers 5b: reviewing a request opens the extension above with the date asked for, in the owner's own day.
  const dayOf = (iso) => { const d = new Date(iso);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
  const reviewAsk = (grant, ask) => { setDeclineFor(null); setExtendFor(grant.id); setExtendTo(dayOf(ask.ends_at)); setExtendReview(null); };
  const submitDecline = async (ask) => {
    const words = declineWords.trim();
    const ok = await run(async () => { await api.post(`/access-requests/${encodeURIComponent(ask.id)}/decline`, words ? { explanation: words } : {}, editor.requestConfig); return true; },
      "Declined. The provider is told, without your name.");
    if (ok) { setDeclineFor(null); setDeclineWords(""); }
  };
  const dayAfter = (iso) => { const d = new Date(iso); d.setDate(d.getDate() + 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

  const setListing = (state) => run(() => editor.execute("listing", { state }), `Listing: ${LISTING_LABEL[state] || state}.`);

  const submitRemoval = async (e) => {
    e.preventDefault();
    if (!removal.target_user_id.trim()) { toast.error("Choose the custodian to remove."); return; }
    if (removal.reason.trim().length < 5) { toast.error("State why this custodian is being removed."); return; }
    await run(() => editor.execute("request_removal", {
      target_user_id: removal.target_user_id.trim(),
      reason: removal.reason.trim(),
      successor_user_id: removal.successor_user_id.trim() || null,
    }), isOwner ? "Removal requested. Approve the transfer of care to finish it." : "Removal requested; the owner decides.");
  };

  const submitApprove = async (row) => {
    // Only the person the picker shows: never a proposed id it could not show.
    const sid = (successor || "").trim();
    if (!sid) { toast.error("Name the new authorized party."); return; }
    if (impact?.stale) { toast.error(impact.stale_message); return; }
    await run(() => editor.execute("approve_removal", { removal_id: row.id, successor_user_id: sid,
                                                                   end_issued_grant_ids: endGrants }),
      "Transfer of care approved.");
  };

  const openApprove = (row) => {
    if (approveFor === row.id) return;  // already open: keep its impact
    // Prefill only a proposed successor the picker can show.
    const proposed = (candidates?.successors || []).some((p) => p.id === row.successor_user_id) ? row.successor_user_id : "";
    setApproveFor(row.id); setSuccessor(proposed); setImpact(null); setEndGrants([]);
  };

  const cancelRemoval = (row) => run(() => editor.execute("cancel_removal", { removal_id: row.id }), "Request cancelled.");
  const undoRemoval = (row) => run(() => editor.execute("undo_removal", { removal_id: row.id }),
    "Removal undone. The transfer of care stays as it was.");

  const toggleRedaction = (key) => setForm((f) => ({
    ...f, redactions: f.redactions.includes(key) ? f.redactions.filter((k) => k !== key) : [...f.redactions, key],
  }));

  // FF-07-R001 (C27): a reader who does not act sees the access, not who holds it.
  // No account id is sent (lead, 11 Nov 2026): a grantee with no name and no email reads by role where there is one.
  const unnamed = (grantee) => (grantee?.role ? `Not named (${nice(grantee.role)})` : "Not named");
  const who = (grant) => (grant.grantee_withheld ? "Not shown" : grant.grantee?.full_name || grant.grantee_email || unnamed(grant.grantee));
  const named = (n, id) => (n?.full_name ? `${n.full_name}${n.role ? ` (${nice(n.role)})` : ""}` : id || "—");

  // The lead, 15 Nov 2026 (the move gap): a grant the horse's previous barn wrote comes as a stub to anyone here who does
  // not act as the owner. One still in effect says who reads the horse and until when, and can be ended; any other
  // says only that it was there and when.
  const elsewhereTitle = (grant) => (grant.id ? (grant.grantee?.full_name || "Not named") : "Access given at a previous barn");
  const elsewhereDetail = (grant) => (grant.id
    ? <>{grant.category_label} · given at a previous barn{grant.ends_at ? ` · until ${fmtDate(grant.ends_at)}` : " · open-ended"}{(grant.redactions || []).length ? ` · redacted: ${grant.redactions.map(nice).join(", ")}` : " · nothing redacted"}</>
    : <>from {fmtDate(grant.starts_at || grant.created_at)}{grant.revoked_at || grant.ends_at ? ` · ended ${fmtDate(grant.revoked_at || grant.ends_at)}` : ""}</>);

  const GrantRow = ({ grant, showActions }) => (
    <li className={rowFrame} data-testid={grant.written_elsewhere ? `ledger-grant-elsewhere-${grant.id || grant.status}` : `ledger-grant-${grant.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[15px] ${text} break-words`}>{grant.written_elsewhere ? elsewhereTitle(grant) : who(grant)}</div>
          <div className={`text-sm ${muted}`}>
            {grant.written_elsewhere ? elsewhereDetail(grant) : <>{grant.category_label}{grant.granted_by_role ? ` · granted by ${nice(grant.granted_by_role)}` : " · granted"} on {fmtDate(grant.created_at)}
            {grant.ends_at ? ` · until ${fmtDate(grant.ends_at)}` : " · open-ended"}
            {(grant.redactions || []).length ? ` · redacted: ${grant.redactions.map(nice).join(", ")}`
              : (grant.redacted_fields || []).length ? " · some records redacted" : " · nothing redacted"}
            {grant.note ? ` · ${grant.note}` : ""}
            {grant.revoke_reason ? ` · ended: ${grant.revoke_reason}` : ""}</>}
          </div>
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={STATUS_TONE[grant.status] || "neutral"}>{grant.status}</StatusPill>
          {peopleShown && !grant.written_elsewhere && <InAppLink to={`/horses/${encodeURIComponent(horseId)}/ledger-view?grant_id=${encodeURIComponent(grant.id)}`} className={`text-sm ${muted} underline`} data-testid={`ledger-grant-preview-${grant.id}`}>
            Preview
          </InAppLink>}
          {peopleShown && !grant.written_elsewhere && <button type="button" className={`text-sm ${muted} underline`} onClick={() => setOpenHistory(openHistory === grant.id ? null : grant.id)} data-testid={`ledger-grant-history-${grant.id}`}>
            History
          </button>}
          {showActions && grant.can_extend && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => { setExtendFor(grant.id); setExtendTo(""); setExtendReview(null); }} data-testid={`ledger-grant-extend-${grant.id}`}>
              Extend
            </button>
          )}
          {showActions && canRevoke(grant) && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => { setRevokeFor(grant.id); setRevokeReason(""); }} data-testid={`ledger-grant-revoke-${grant.id}`}>
              End Access
            </button>
          )}
        </div>
      </div>
      {openHistory === grant.id && (
        <ul className={`mt-3 space-y-1 text-sm ${muted}`}>
          {(grant.history || []).map((h, i) => (
            <li key={i}>{fmtDate(h.at)} · {h.event}{h.event === "extended" && h.previous_ends_at ? ` · from ${fmtDate(h.previous_ends_at)} to ${fmtDate(h.ends_at)}${h.confirmed ? ", confirmed by the person extending" : ""}` : ""}{h.reason ? ` · ${h.reason}` : ""}{h.via ? ` · via ${h.via}` : ""}</li>
          ))}
        </ul>
      )}
      {showActions && asks.filter((a) => a.grant_id === grant.id).map((ask) => (
        <div key={ask.id} className="mt-3 space-y-2 text-sm" data-testid={`ledger-access-ask-${ask.id}`}>
          <div className={text}>{ask.provider?.full_name || "The provider"} asked for this access to last until {fmtDate(ask.ends_at)}.</div>
          {ask.note && <div className={`${muted} break-words`} data-testid={`ledger-access-ask-note-${ask.id}`}>They said: {ask.note}</div>}
          <div className={muted}>Nothing changes until you extend it.</div>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={saving || editor.disabled} onClick={() => reviewAsk(grant, ask)} className={`${button} ${text}`} data-testid={`ledger-access-ask-review-${ask.id}`}>Review the Extension</button>
            <button type="button" disabled={saving || editor.disabled} onClick={() => { setDeclineFor(ask.id); setDeclineWords(""); }} className={`${button} ${muted}`} data-testid={`ledger-access-ask-decline-${ask.id}`}>Decline</button>
          </div>
          {declineFor === ask.id && (
            <div className="space-y-2" data-testid={`ledger-access-decline-form-${ask.id}`}>
              <label className={`block ${muted}`} htmlFor={`ledger-access-decline-words-${ask.id}`}>Why (optional). This is sent to the provider; it doesn&apos;t say who declined.</label>
              <textarea id={`ledger-access-decline-words-${ask.id}`} maxLength={500} rows={2} value={declineWords} onChange={(e) => setDeclineWords(e.target.value)} className={input} data-testid="ledger-access-decline-words" />
              <div className="flex flex-wrap gap-2">
                <button type="button" disabled={saving || editor.disabled} onClick={() => submitDecline(ask)} className={`${button} ${text}`} data-testid="ledger-access-decline-confirm">Decline the Request</button>
                <button type="button" onClick={() => setDeclineFor(null)} className={`${button} ${muted}`}>Cancel</button>
              </div>
            </div>
          )}
        </div>
      ))}
      {extendFor === grant.id && (
        <div className="mt-3 flex flex-col sm:flex-row sm:items-center gap-2" data-testid={`ledger-extend-form-${grant.id}`}>
          <label className={`text-sm ${muted}`} htmlFor={`ledger-extend-to-${grant.id}`}>New end date (now {fmtDate(grant.ends_at)})</label>
          <input id={`ledger-extend-to-${grant.id}`} disabled={editor.busy || editor.pending || editor.locked} type="date" min={dayAfter(grant.ends_at)} value={extendTo} onChange={(e) => { setExtendTo(e.target.value); setExtendReview(null); }} className={input} data-testid="ledger-extend-to" />
          {!extendReview && <button type="button" disabled={saving || editor.disabled} onClick={() => reviewExtend(grant)} className={`${button} ${text}`} data-testid="ledger-extend-review">Review the Extension</button>}
          <button type="button" onClick={() => editor.guardLeave(() => { setExtendFor(null); setExtendReview(null); })} className={`${button} ${muted}`}>Cancel</button>
        </div>
      )}
      {extendFor === grant.id && extendReview && (
        <div className={`mt-2 space-y-2 text-sm`} data-testid={`ledger-extend-review-${grant.id}`}>
          <div className={text}>{extendReview.category_label}{extendReview.purpose ? ` · for: ${extendReview.purpose}` : ""}</div>
          <div className={muted} data-testid="ledger-extend-review-dates">Ends {fmtDate(extendReview.ends_at)} instead of {fmtDate(extendReview.previous_ends_at)}. What they see doesn't change; they keep seeing it for longer.</div>
          <div className={muted}>{extendReview.redacted_fields?.length ? `Still hidden from them: ${extendReview.redacted_fields.map(nice).join(", ")}.` : "Nothing hidden."}</div>
          <ul className={`${muted} list-disc pl-5`} data-testid="ledger-extend-review-limitations">
            {(extendReview.limitations || []).map((l) => <li key={l}>{l}</li>)}
          </ul>
          <button type="button" disabled={saving || editor.disabled} onClick={() => submitExtend(grant)} className={`${button} ${text}`} data-testid="ledger-extend-confirm">Confirm and Extend</button>
        </div>
      )}
      {revokeFor === grant.id && (
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          <input disabled={editor.busy || editor.pending || editor.locked} value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} placeholder="Reason for ending this access" className={input} data-testid="ledger-revoke-reason" />
          <button type="button" disabled={saving || editor.disabled} onClick={() => submitRevoke(grant)} className={`${button} ${text}`} data-testid="ledger-revoke-confirm">Confirm</button>
          <button type="button" onClick={() => editor.guardLeave(() => setRevokeFor(null))} className={`${button} ${muted}`}>Cancel</button>
        </div>
      )}
    </li>
  );

  // The move gap: a removal the previous barn wrote, as a stub (what it was and when, never who or why).
  const RemovalRow = ({ row }) => (row.written_elsewhere ? (
    <li className={rowFrame} data-testid={`custodian-removal-elsewhere-${row.status}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[15px] ${text} break-words`}>A custodian removal at a previous barn</div>
          <div className={`text-sm ${muted}`}>requested {fmtDate(row.created_at)}{row.effective_at ? ` · took effect ${fmtDate(row.effective_at)}` : ""}</div>
        </div>
        <div className="self-start sm:self-auto"><StatusPill tone={REMOVAL_TONE[row.status] || "neutral"}>{nice(row.status)}</StatusPill></div>
      </div>
    </li>
  ) : (
    <li className={rowFrame} data-testid={`custodian-removal-${row.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[15px] ${text} break-words`}>Remove {peopleShown ? named(row.target, row.target_user_id) : `a ${nice(row.target_role || "custodian")}`}</div>
          <div className={`text-sm ${muted}`}>
            {peopleShown ? <>asked by {nice(row.initiated_by_role)} on {fmtDate(row.created_at)} · {row.reason}</> : <>requested {fmtDate(row.created_at)}</>}
            {row.successor_user_id ? ` · new authorized party: ${named(row.successor, row.successor_user_id)}` : ""}
          </div>
          {row.status === "blocked_account_standing" && row.account_standing?.remedy && (
            <div className="text-sm text-equine-clay mt-1" data-testid={`custodian-removal-remedy-${row.id}`}>{row.account_standing.remedy}</div>
          )}
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={REMOVAL_TONE[row.status] || "neutral"}>{nice(row.status)}</StatusPill>
          {isOwner && (row.status === "pending_owner_approval" || row.status === "blocked_account_standing") && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => openApprove(row)} data-testid={`custodian-removal-approve-${row.id}`}>
              Approve Transfer of Care
            </button>
          )}
          {isOwner && row.status === "approving" && (
            <button type="button" disabled={saving || editor.disabled} className={`text-sm ${muted} underline`} onClick={() => run(() => editor.execute("approve_removal", { removal_id: row.id, successor_user_id: row.successor_user_id }), "Transfer of care finished.")} data-testid={`custodian-removal-finish-${row.id}`}>
              Finish Transfer of Care
            </button>
          )}
          {canUndo && row.status === "approved" && (
            <button type="button" disabled={saving || editor.disabled} className="text-sm text-equine-inkMuted underline" onClick={() => undoRemoval(row)} data-testid={`custodian-removal-undo-${row.id}`}>
              Undo Removal
            </button>
          )}
          {canUndo && undoUnfinished(row) && (
            <button type="button" disabled={saving || editor.disabled} className="text-sm text-equine-inkMuted underline" onClick={() => undoRemoval(row)} data-testid={`custodian-removal-finish-undo-${row.id}`}>
              Finish Undo
            </button>
          )}
          {peopleShown && (isOwner || row.initiated_by_user_id === user?.id) && (row.status === "pending_owner_approval" || row.status === "blocked_account_standing") && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => cancelRemoval(row)} data-testid={`custodian-removal-cancel-${row.id}`}>
              Cancel
            </button>
          )}
        </div>
      </div>
      {approveFor === row.id && (
        <div className="mt-3 space-y-2">
          {impact && (
            <div className={`text-sm ${muted} space-y-1`} data-testid="custodian-removal-impact">
              {impact.stale && <div className="text-equine-clay" data-testid="custodian-removal-stale">{impact.stale_message}</div>}
              <div>{impact.effect}</div>
              {impact.trainer_handover && <div>{impact.trainer_handover}</div>}
              {impact.issued_grants?.length > 0 && (
                <fieldset data-testid="custodian-removal-issued-grants">
                  <legend>{impact.issued_grants_note}</legend>
                  {impact.issued_grants.map((g) => (
                    <label key={g.id} className="flex items-center gap-2 py-1 min-h-11">
                      <input type="checkbox" checked={endGrants.includes(g.id)} onChange={() => setEndGrants((ids) => (ids.includes(g.id) ? ids.filter((i) => i !== g.id) : [...ids, g.id]))} data-testid={`custodian-removal-end-${g.id}`} />
                      End {nice(g.category || g.grant_type)} access for {named(g.grantee, g.grantee_email || unnamed(g.grantee))}
                    </label>
                  ))}
                </fieldset>
              )}
              {impact.open_tasks?.length > 0 && (
                <div data-testid="custodian-removal-open-tasks">
                  {impact.open_tasks_note}
                  <ul className="list-disc pl-5">{impact.open_tasks.map((t) => <li key={t.id}>{t.title || "Task"}{t.scheduled_at ? ` · ${fmtDate(t.scheduled_at)}` : ""}</li>)}</ul>
                </div>
              )}
            </div>
          )}
          <div className="flex flex-col sm:flex-row gap-2">
            {PeoplePick({ value: successor, onChange: setSuccessor, people: candidates?.successors, placeholder: "New authorized party", testid: "custodian-removal-successor" })}
            <button type="button" disabled={saving || editor.disabled || !impact || impact.stale} onClick={() => submitApprove(row)} className={`${button} ${text}`} data-testid="custodian-removal-approve-confirm">Approve</button>
            <button type="button" onClick={() => editor.guardLeave(() => { setApproveFor(null); setImpact(null); setEndGrants([]); })} className={`${button} ${muted}`}>Back</button>
          </div>
        </div>
      )}
    </li>
  ));

  return (
    <div id={showForm ? undefined : shareAnchor} data-testid="horse-ledger-access-panel" data-viewer-role={viewerRole || ""}>
      <CareEditorStatus editor={editor} />
      {startShare && !canShare && <p className="text-sm text-equine-inkMuted mb-2" data-testid="horse-ledger-share-unavailable">Sharing this horse isn&apos;t available to you.</p>}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-3">
        <div>
          <div className="label-eyebrow">Ledger Access</div>
          <div className={`text-sm ${muted}`}>
            Who may read this horse&apos;s ledger. {isOwner ? "You see everything about this horse and decide who else does." : "The owner sees everything and may end any access at any time."}
          </div>
        </div>
        {viewerRole && peopleShown && (
          <button type="button" onClick={() => editor.guardLeave(() => setShowForm((v) => !v))} className={`${button} ${text}`} data-testid="ledger-grant-open">
            {showForm ? "Close" : "Share Passport"}
          </button>
        )}
      </div>

      <div className={`${rowFrame} mb-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2`} data-testid="horse-listing">
        <div className={`text-sm ${text}`}>
          Listing: <span className={muted}>{LISTING_LABEL[data.listing?.state] || nice(data.listing?.state)}</span>
          <span className={`block text-sm ${muted}`}>Prospective trainers, facilities, buyers, and lessees can be granted access only while the horse is listed.</span>
        </div>
        {canSetListing && (
          <div><select value={listing || data.listing?.state || "not_listed"} onChange={(e) => setListingDraft(e.target.value)} disabled={(saving || editor.disabled) || editor.busy || editor.pending || editor.locked} className={`${input} sm:w-56`} data-testid="horse-listing-select">
            {(data.listing_states || []).map((s) => <option key={s} value={s}>{LISTING_LABEL[s] || nice(s)}</option>)}
          </select>{listing && <button type="button" disabled={editor.disabled} onClick={() => setListing(listing)}>Save Listing</button>}</div>
        )}
      </div>

      {showForm && (
        <form id="share-passport" onSubmit={submitReview} className={`${rowFrame} mb-3 space-y-2`} data-testid="ledger-grant-form">
          <PrivacyNudge context="ledger" tone="light" />
          <label className={`text-sm ${muted} block`}>
            Who is this for
            <select disabled={editor.busy || editor.pending || editor.locked} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} className={input} data-testid="ledger-grant-category">
              {categories.map((c) => (
                <option key={c.key} value={c.key} disabled={!c.allowed_now}>
                  {c.label}{c.requires && !c.allowed_now ? ` (horse must be ${c.requires})` : ""}
                </option>
              ))}
            </select>
          </label>
          {chosen && <div className={`text-sm ${muted}`}>Accounts: {chosen.grantee_roles.map(nice).join(", ")}.</div>}
          <input disabled={editor.busy || editor.pending || editor.locked} value={form.target} onChange={(e) => setForm({ ...form, target: e.target.value })} placeholder="Their email or user id" className={input} data-testid="ledger-grant-target" />
          <fieldset className={`text-sm ${muted}`} data-testid="ledger-grant-redactions">
            <legend className="mb-1">Redact (optional — identity only)</legend>
            {hideOptions.map((r) => (
              <label key={r.key} className="flex items-center gap-2 py-1">
                <input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={form.redactions.includes(r.key)} onChange={() => toggleRedaction(r.key)} data-testid={`ledger-grant-redact-${r.key}`} />
                {r.label}
              </label>
            ))}
            {form.category === "provider" && data.provider_identity_rule && (
              <div className="mt-1" data-testid="ledger-provider-identity-rule">{data.provider_identity_rule}</div>
            )}
            <div className="mt-1" data-testid="ledger-no-hide-rule">{data.no_hide_rule}</div>
          </fieldset>
          <label className={`text-sm ${muted} block`}>
            What is this access for
            <input disabled={editor.busy || editor.pending || editor.locked} value={form.purpose} maxLength={300} onChange={(e) => setForm({ ...form, purpose: e.target.value })} placeholder="e.g. pre-purchase exam with Dr Lee" className={input} data-testid="ledger-grant-purpose" />
          </label>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className={`text-sm ${muted}`}>
              Ends on (optional; open-ended if blank)
              <input disabled={editor.busy || editor.pending || editor.locked} type="date" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} className={input} data-testid="ledger-grant-ends" />
            </label>
            <label className={`text-sm ${muted}`}>
              Note (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className={input} data-testid="ledger-grant-note" />
            </label>
          </div>
          {review ? (
            <>
              <ShareReview review={review} muted={muted} text={text} />
              <div className="flex flex-col sm:flex-row gap-2">
                <button type="button" onClick={submitGrant} disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="ledger-grant-submit">
                  {saving ? "Saving…" : `Share With ${recipientName(review.recipient)}`}
                </button>
                <button type="button" onClick={() => setReview(null)} className={`${button} ${muted}`} data-testid="ledger-grant-edit">Edit</button>
              </div>
            </>
          ) : (
            <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="ledger-grant-review">
              {saving ? "Preparing…" : "Review"}
            </button>
          )}
        </form>
      )}

      {live.length === 0 && past.length === 0 && held.length === 0 ? (
        <div className={`text-sm ${muted}`} data-testid="ledger-grants-empty">No ledger access granted on this horse.</div>
      ) : (
        <>
          {live.length > 0 && <ul className="space-y-2">{live.map((g, i) => <React.Fragment key={g.id || `elsewhere-${i}`}>{GrantRow({ grant: g, showActions: true })}</React.Fragment>)}</ul>}
          {held.length > 0 && (
            <ul className="space-y-2" data-testid="held-grants">
              {held.map((g, i) => (
                <li key={g.id || `elsewhere-${i}`} className={`${rowFrame} text-sm`} data-testid={`held-grant-${g.id || `elsewhere-${i}`}`}>
                  <span className={text}>{g.written_elsewhere ? "Access given at a previous barn" : who(g)}</span>
                  <span className={muted}> · on hold since the horse changed owners{g.held_waiting ? `, ${g.held_waiting}` : ""}.</span>
                </li>
              ))}
              {/* Keeping a held share leaves its issuer as it was (core/transfer_grant_review.confirm). */}
              <li className={`text-sm ${muted}`} data-testid="held-grants-notes-rule">
                Keeping one of these leaves who gave it unchanged, so it carries the horse's provider visit notes only if that person still decides as the horse's owner.
              </li>
            </ul>
          )}
          {past.length > 0 && (
            <details className="mt-3">
              <summary className={`text-sm ${muted} cursor-pointer`}>Ended Access ({past.length})</summary>
              <ul className="space-y-2 mt-2">{past.map((g, i) => <React.Fragment key={g.id || `elsewhere-${i}`}>{GrantRow({ grant: g, showActions: false })}</React.Fragment>)}</ul>
            </details>
          )}
        </>
      )}

      <div className="mt-5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-2">
        <div>
          <div className="label-eyebrow">Transfer of Care</div>
          <div className={`text-sm ${muted}`}>
            Removing a barn owner, barn manager, or trainer needs a stated reason and is final only when the owner approves the new authorized party. Nothing the removed party already holds is taken away.
          </div>
        </div>
        {viewerRole && peopleShown && (
          <button type="button" onClick={() => setShowRemoval((v) => !v)} className={`${button} ${text}`} data-testid="custodian-removal-open">
            {showRemoval ? "Close" : "Request Removal"}
          </button>
        )}
      </div>
      {showRemoval && (
        <form onSubmit={submitRemoval} className={`${rowFrame} mb-3 space-y-2`} data-testid="custodian-removal-form">
          {PeoplePick({ value: removal.target_user_id, onChange: (v) => setRemoval({ ...removal, target_user_id: v }), people: candidates?.targets, placeholder: "Custodian to remove", testid: "custodian-removal-target" })}
          <input disabled={editor.busy || editor.pending || editor.locked} value={removal.reason} onChange={(e) => setRemoval({ ...removal, reason: e.target.value })} placeholder="Why (required)" className={input} data-testid="custodian-removal-reason" />
          {PeoplePick({ value: removal.successor_user_id, onChange: (v) => setRemoval({ ...removal, successor_user_id: v }), people: candidates?.successors, placeholder: "Proposed new authorized party", optional: true, testid: "custodian-removal-successor-proposed" })}
          <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="custodian-removal-submit">
            {saving ? "Saving…" : "Request"}
          </button>
        </form>
      )}
      {data.removed_elsewhere?.count > 0 && (
        <p className={`text-sm ${muted} mb-2`} data-testid="custodian-removed-elsewhere">
          {data.removed_elsewhere.count === 1 ? "One person was" : `${data.removed_elsewhere.count} people were`} removed from this horse&apos;s care at a previous barn{(data.removed_elsewhere.dates || []).length ? ` (${data.removed_elsewhere.dates.map(fmtDate).join(", ")})` : ""}. They stay removed here.
        </p>
      )}
      {openRemovals.length > 0 && <ul className="space-y-2">{openRemovals.map((r, i) => <React.Fragment key={r.id || `elsewhere-${i}`}>{RemovalRow({ row: r })}</React.Fragment>)}</ul>}
      {closedRemovals.length > 0 && (
        <details className="mt-3">
          <summary className={`text-sm ${muted} cursor-pointer`}>Past Requests ({closedRemovals.length})</summary>
          <ul className="space-y-2 mt-2">{closedRemovals.map((r, i) => <React.Fragment key={r.id || `elsewhere-${i}`}>{RemovalRow({ row: r })}</React.Fragment>)}</ul>
        </details>
      )}
    </div>
  );
}

// Providers 5b: what a provider's request for more time says, in their own words, and never who decided.
const askLine = (r) => {
  if (!r) return null;
  if (r.status === "open") return `You asked for access until ${fmtDate(r.ends_at)}. The owner decides; nothing changes until they extend it.`;
  if (r.status === "extended") return `The owner extended your access to ${fmtDate(r.extended_to)}.`;
  if (r.status === "declined") return `The owner side declined more time on ${fmtDate(r.decided_at)}. ${r.explanation ? `They said: ${r.explanation}` : "No explanation was given."}`;
  if (r.status === "lapsed") return "Your request for more time no longer applies.";
  return null;   // withdrawn: nothing to say
};

function AskForTime({ grantId, offer, onChanged }) {
  const [open, setOpen] = useState(false);
  const [to, setTo] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const request = offer.request;
  const line = askLine(request);
  const minDay = (() => { const d = new Date(offer.ends_at); d.setDate(d.getDate() + 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; })();
  const act = async (fn, ok) => {
    setBusy(true);
    try { await fn(); toast.success(ok); setOpen(false); setTo(""); setNote(""); onChanged(); }
    catch (error) { toast.error(detailText(error?.response?.data?.detail, "That didn't work. Try again.")); onChanged(); }
    finally { setBusy(false); }
  };
  const send = () => {
    if (!to) { toast.error("Choose the date you'd like access until."); return; }
    act(() => api.post("/service-provider/access-requests", { grant_id: grantId, ends_at: endOfDayIso(to), ...(note.trim() ? { note: note.trim() } : {}) }),
      "Asked. The owner is told.");
  };
  return (
    <div className="mt-2 space-y-2 text-sm" data-testid={`my-ledger-ask-${grantId}`}>
      <div className="text-equine-inkMuted">Access until {fmtDate(offer.ends_at)}.</div>
      {line && <div className="text-equine-ink break-words" role="status" data-testid={`my-ledger-ask-status-${grantId}`}>{line}</div>}
      {request?.status === "open" && (
        <button type="button" disabled={busy} className="text-sm text-equine-inkMuted underline min-h-11" data-testid={`my-ledger-ask-withdraw-${grantId}`}
          onClick={() => act(() => api.post(`/service-provider/access-requests/${encodeURIComponent(request.id)}/withdraw`), "Request withdrawn.")}>
          Withdraw the Request
        </button>
      )}
      {offer.ask_after_visit && <div className="text-equine-inkMuted" data-testid={`my-ledger-ask-after-visit-${grantId}`}>You can ask again after your next completed visit with this horse.</div>}
      {offer.can_ask && !open && (
        <button type="button" className="text-sm text-equine-inkMuted underline min-h-11" onClick={() => setOpen(true)} data-testid={`my-ledger-ask-open-${grantId}`}>Ask for More Time</button>
      )}
      {offer.can_ask && open && (
        <div className="space-y-2" data-testid={`my-ledger-ask-form-${grantId}`}>
          <label className="block text-equine-inkMuted" htmlFor={`my-ledger-ask-to-${grantId}`}>Access until</label>
          <input id={`my-ledger-ask-to-${grantId}`} type="date" min={minDay} value={to} onChange={(e) => setTo(e.target.value)} className="w-full bg-white border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac" data-testid="my-ledger-ask-to" />
          <label className="block text-equine-inkMuted" htmlFor={`my-ledger-ask-note-${grantId}`}>Why (optional). The owner reads this.</label>
          <textarea id={`my-ledger-ask-note-${grantId}`} rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} className="w-full bg-white border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac" data-testid="my-ledger-ask-note" />
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={busy} onClick={send} className="btn-secondary min-h-11" data-testid="my-ledger-ask-send">Send the Request</button>
            <button type="button" onClick={() => setOpen(false)} className="text-sm text-equine-inkMuted underline min-h-11">Cancel</button>
          </div>
        </div>
      )}
    </div>
  );
}

// The grantee's side: the horses this person may read under an FD-27 grant. ``askForTime`` (the provider's horses page):
// a provider may ask the owner side for more time on access with an end date (Providers 5b; 404 while it is off).
export function MyLedgerAccessCard({ className = "", askForTime = false }) {
  const [items, setItems] = useState(null);
  const [offers, setOffers] = useState({});
  // With askForTime (the provider's horses page) the card shows only once asking is on: switched off, the page is as
  // it was (Providers 5b is dormant until both of its switches are on).
  const [asking, setAsking] = useState(null);
  const loadOffers = useCallback(() => {
    if (!askForTime) return;
    api.get("/service-provider/access-requests")
      .then((r) => { setOffers(Object.fromEntries((r.data?.items || []).map((o) => [o.grant_id, o]))); setAsking(true); })
      // Only "switched off" (404) hides the card; any other failure keeps what it showed, so a blip hides nothing.
      .catch((error) => { if (error?.response?.status === 404) { setOffers({}); setAsking(false); } });
  }, [askForTime]);
  useEffect(() => {
    api.get("/me/ledger-access")
      .then((r) => setItems(r.data?.items || []))
      .catch(() => setItems([]));
    loadOffers();
  }, [loadOffers]);
  if (!items || items.length === 0 || (askForTime && asking !== true)) return null;
  return (
    <div className={className} data-testid="my-ledger-access-card">
      <div className="label-eyebrow mb-2">Ledger Access</div>
      <div className="text-sm text-equine-inkMuted mb-3">
        Horses whose ledger you may read. The owner may end this access at any time.
      </div>
      <ul className="space-y-2">
        {items.map((g) => (
          <li key={g.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 text-sm" data-testid={`my-ledger-grant-${g.id}`}>
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <span className="text-equine-ink">{g.horse?.name || g.horse_id} · {g.category_label}</span>
              {g.held_note
                ? <span className="text-equine-inkMuted" role="status" data-testid={`my-ledger-grant-held-${g.id}`}>{g.held_note}</span>
                : <InAppLink to={`/horses/${encodeURIComponent(g.horse_id)}/ledger-view?grant_id=${encodeURIComponent(g.id)}`} className="text-equine-inkMuted underline">Open Ledger View</InAppLink>}
            </div>
            {offers[g.id] && <AskForTime grantId={g.id} offer={offers[g.id]} onChanged={loadOffers} />}
          </li>
        ))}
      </ul>
    </div>
  );
}
