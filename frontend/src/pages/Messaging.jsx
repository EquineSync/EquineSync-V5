import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link, useInRouterContext, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, fmtDate, activeBarn } from "../lib/api";
import { afterOpens } from "../lib/messageViews";
import usePrivateAttachments from "../hooks/usePrivateAttachments";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import MessageCareRecipients from "../components/MessageCareRecipients";
import useCommunicationDraft from "../hooks/useCommunicationDraft";
import OwnerMessageDraft from "../components/OwnerMessageDraft";
import { CommunicationDraftStatus } from "../components/OwnerUpdateEditors";
import { CorrectionLineage, MessageCorrectionEditor } from "../components/MessageCorrection";
import MessageOutcomes from "../components/MessageOutcomes";
import MarkAllRead from "../components/MarkAllRead";
import { OPENS_NOTE } from "../lib/messageOpens";
import SharedListingCard, { ShareFromLink, SharedListingDraft } from "../features/directory/SharedListing";
// FF-28-R009: the barn's management read every message's recipient outcomes (they read the barn's whole inbox).
const OUTCOME_READERS = ["admin", "barn_owner", "barn_manager"];
// Only barn management posts a message with no person addressed (it reaches every member).
const BARN_NOTICE_POSTERS = ["admin", "barn_owner", "barn_manager"];
const BARN_NOTICE_REFUSED = "Only barn management can post a message that is not addressed to a person. Choose a horse and the people you want to reach.";
// FF-28-R010 PR 1: draft_attachment_ids are the private draft files the message carries; every composer starts with an
// empty list (a new page, after a send, a lock or a discard). A chosen file that goes missing holds Send, and so does a
// listed file that isn't chosen, until the author adds it to the message or removes it: nothing left in the draft's file
// store, or left out of one message, can go with the next unseen. A draft saved before this change restores with an empty
// list, so each of its files waits to be added once. The list stays in the draft and is never sent to POST /messages.
const EMPTY_FORM = { subject: "", body: "", visibility: "staff_only", draft_attachment_ids: [] };
const MAX_DRAFT_FILES = 20;
// FF-28-R012 PR 1: the inbox says in words whether it is loading, couldn't load, or has nothing, so a failed read never
// reads as "no messages".
const LIST_FAILED = "Messages couldn't be loaded. Nothing has been changed. Try again.";
const UNREAD_UNAVAILABLE = "Unread messages aren't available now. Open All Messages from the menu.";
const LIST_STALE = "Messages couldn't be refreshed. What's shown may be out of date. Try again.";

// `view` (FF-28-R001 Unread): "unread" reads the inbox as Unread, only what this reader was sent and hasn't opened.
export default function Messaging({ view } = {}) {
  const { user } = useAuth();
  return <MessagingWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role, view])} user={user} view={view} />;
}
// FF-28-R001: /messaging?conversation=<id> (a bell notice's link) opens that
// conversation above the inbox: the message and its replies, each under the
// inbox's own rule (GET /messages/{id}/conversation). Shown only where the
// page runs in the router, which the app always does. A locked session
// (protected-draft onLock) clears it with the inbox and reads nothing more.
// FF-28-R009 PR 1 (dormant): once it shows, onShown records the reader's opens. A lock bumps `generation` at once, so
// an answer that lands after it, even before the sealed page is drawn, shows nothing and records nothing.
// FF-28-R001 Unread: opened from Unread (`view`), it goes back to Unread.
function OpenConversation({ requestContext, refresh, sealed, renderMessage, onShown, generation, view }) {
  const [params] = useSearchParams();
  const id = params.get("conversation");
  const [state, setState] = useState({ id: null, status: "idle", messages: [] });
  const heading = useRef(null);
  const shown = useRef(onShown);
  shown.current = onShown;
  useEffect(() => {
    if (!id || sealed) { setState({ id: null, status: "idle", messages: [] }); return undefined; }
    let live = true;
    const version = generation.current;
    const current = () => live && version === generation.current;
    setState(current => current.id === id ? current : { id, status: "loading", messages: [] });
    api.get(`/messages/${encodeURIComponent(id)}/conversation`, requestContext)
      .then(r => {
        if (!current()) return;
        const messages = Array.isArray(r.data?.messages) ? r.data.messages : [];
        setState({ id, status: "ready", messages });
        try { shown.current?.(messages); } catch { /* recording an open never hides what is shown */ }
      })
      .catch(() => { if (current()) setState({ id, status: "unavailable", messages: [] }); });
    return () => { live = false; };
  }, [id, requestContext, refresh, sealed, generation]);
  useEffect(() => { if (state.status === "ready" || state.status === "unavailable") heading.current?.focus(); }, [state.id, state.status]);
  if (!id || sealed) return null;
  return (
    <Card className="mb-6" data-testid="message-conversation">
      <div className="flex items-center justify-between gap-3 mb-2">
        <h2 ref={heading} tabIndex={-1} className="font-display text-2xl focus:outline-none">Conversation</h2>
        <Link to={view === "unread" ? "/messaging/unread" : "/messaging"} className="inline-flex items-center min-h-[44px] text-sm underline" data-testid="message-conversation-close">
          {view === "unread" ? "Back to Unread Messages" : "Show all messages"}
        </Link>
      </div>
      {state.status === "loading" && <p className="text-sm text-equine-inkMuted" data-testid="message-conversation-loading">Opening the conversation…</p>}
      {state.status === "unavailable" && <p role="status" className="text-sm" data-testid="message-conversation-unavailable">This conversation is not available here. It may be in another barn, or no longer shared with you.</p>}
      {state.status === "ready" && state.messages.some(m => Array.isArray(m.opened_by)) && <p className="text-sm text-equine-inkMuted" data-testid="message-conversation-opens-note">{OPENS_NOTE}</p>}
      {state.status === "ready" && state.messages.map(m => renderMessage(m, "conversation-"))}
    </Card>
  );
}

function MessagingWorkspace({ user, view }) {
  const inRouter = useInRouterContext();
  const [refresh, setRefresh] = useState(0);
  const [sealed, setSealed] = useState(0);
  const [messages, setMessages] = useState([]);
  const [unreadAsOf, setUnreadAsOf] = useState(null);   // FF-28-R001 Unread: when the list on screen was read
  // loading → ready; a failed read is "error" before any list and "stale" after one (the list stays, said to be out of
  // date); Retry reads again as "loading" or "refreshing"; "locked" once the session locks, when the list is hidden.
  const [listState, setListState] = useState("loading");
  const latestRead = useRef(0);   // only the newest read may say what the inbox holds
  const locked = useRef(false);   // once the session locks, nothing reads the inbox again (a correction saved late included)
  const retryFocused = useRef(false);
  const inboxHeading = useRef(null);
  const subjectField = useRef(null);
  const fieldId = useId();
  const [form, setForm] = useState(EMPTY_FORM);
  // FF-27 D5: the directory listing a Share link attached (?share=), sent with this message only while it is attached.
  // It is kept apart from the draft form, so an older server is never sent the field and a saved draft never holds it.
  const [shared, setShared] = useState(null);
  const [clearShare, setClearShare] = useState(0);
  const [recipientsReady, setRecipientsReady] = useState(true);
  const [recipientRefresh, setRecipientRefresh] = useState(0);
  // FD-2026-09-20-27: a minor-safety refusal explains itself to the sender.
  const [blocked, setBlocked] = useState(null);
  // FF-28-R011: the author's own message being corrected, by id.
  const [correcting, setCorrecting] = useState(null);
  // G1 WS-E communications: attachments (-010) and read acknowledgment (-009)
  const attachments = usePrivateAttachments({ adapter: "message_composer" });
  const files = attachments.files;
  const [uploading, setUploading] = useState(false);
  const uploaded = useRef([]);
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  // FF-28-R010 PR 1: restores and file list reads, so files are judged only against a list read after the last restore.
  const listReadsNow = useRef(0), restoreMark = useRef(-1), relist = useRef(false);
  const draft = useCommunicationDraft({ adapter: "message_composer", form, setForm, emptyForm: EMPTY_FORM, label: "Message",
    // A restore before the first list read needs no second one: that first read comes after it.
    onRestored: () => { relist.current = listReadsNow.current > 0; },
    validate: () => !form.subject.trim() || !form.body.trim() ? "Add a subject and message before sending." : !form.horse_id && !BARN_NOTICE_POSTERS.includes(user?.role) ? BARN_NOTICE_REFUSED : (form.horse_id || form.selected_recipient_ids?.length) && !recipientsReady ? "Review current care recipients before sending. Your draft remains held." : null,
    onLeaveSubmit: () => send(),
    command: (request_id, requestContext) => {
      const { draft_attachment_ids: _chosen, ...fields } = form;   // the draft's own record, never part of the send
      return api.post("/messages", { ...fields, request_id, ...(uploaded.current.length ? { attachment_ids: uploaded.current } : {}),
        ...(shared ? { shared_listing_id: shared.listing_id } : {}) }, requestContext);
    },
    receiptPath: id => `/messages/send-receipts/${id}`,
    onLock: () => { generation.current += 1; setShared(null); attachments.clearDisplay(); uploaded.current = []; setUploading(false); setBlocked(null); setMessages([]); locked.current = true; setListState("locked"); setSealed(n => n + 1); },
    onError: err => { if (form.horse_id && [403, 404, 409].includes(err?.response?.status)) setRecipientRefresh(value => value + 1); const detail = err?.response?.data?.detail; if (detail?.notice) setBlocked(detail.notice); else toast.error(typeof detail === "string" ? detail : [detail?.message || "The message could not be sent.", detail?.hint].filter(Boolean).join(" ")); },
    onSuccess: () => { attachments.clearDisplay(); uploaded.current = []; setShared(null); setClearShare(n => n + 1); load(); },
  });
  const sending = uploading || draft.busy;
  // FF-28-R010 PR 1: a file the draft chose that isn't in its file list is unavailable, and holds Send until removed.
  // While the list can't be read, none of the chosen files can be confirmed.
  const fileNames = useRef(new Map());
  for (const f of files) fileNames.current.set(f.attachment_id, f.name);
  const chosenFiles = Array.isArray(form.draft_attachment_ids) ? form.draft_attachment_ids : [];
  const chosenSet = new Set(chosenFiles);
  const listedFiles = new Set(files.map((f) => f.attachment_id));
  // Files are judged once the private draft has opened and the file list has been read since the form was last
  // restored. Until the draft opens, the form's list is the empty one it starts with, and its files would look as if
  // they weren't part of the message. A failed write after the open leaves the form as the author's, and Send preserves
  // it again, so its files can still be judged. A draft reopening, locked or done, stuck at open, or in conflict has no
  // form to judge them against; a conflict that ends without a restore leaves the page's own form, judged again. Every
  // restore may bring files another tab added, so the list is read again first, once nothing is being preserved. A list
  // read offline holds only this device's copies, if any: it can't say a file is gone.
  const recoveryStatus = draft.recovery?.status;
  const recoveryReady = Boolean(draft.recovery?.ready);
  listReadsNow.current = attachments.reads || 0;
  // Review retained copies -> Continue with this copy: the hook reports not ready until the chosen copy is restored
  // (useProtectedDraft), and the page holds too until that copy's form reaches it. Until then, nothing is judged and
  // nothing can be sent, so the form it replaces can't go.
  // A second click while one copy is written is ignored, so it can't end the hold early or write another copy.
  const [choosingCopy, setChoosingCopy] = useState(false);
  const choosing = useRef(false);
  const chooseConflict = draft.recovery?.chooseConflict;
  const statusDraft = draft.recovery ? { ...draft, recovery: { ...draft.recovery, chooseConflict: async (id) => {
    if (choosing.current) return undefined;
    choosing.current = true; setChoosingCopy(true);
    try { return await chooseConflict(id); } finally { choosing.current = false; setChoosingCopy(false); }
  } } } : draft;
  const draftOpened = useRef(false);
  if (recoveryReady) draftOpened.current = true;
  else if (["inactive", "preparing", "unavailable", "conflict", "locked", "completed"].includes(recoveryStatus)) draftOpened.current = false;
  const listCurrent = listReadsNow.current > restoreMark.current && !relist.current;
  const listOffline = Boolean(attachments.offline) || files.some((f) => f.offline);
  const listUnreadable = Boolean(attachments.error) || listOffline;
  const filesSettled = !choosingCopy && attachments.ready && draftOpened.current && listCurrent && !listOffline;
  // While a chosen copy is opened (the draft is still in conflict as the hook reads it), the files are being checked.
  const filesUncheckable = listUnreadable || (!choosingCopy && !draftOpened.current && ["conflict", "error", "unavailable"].includes(recoveryStatus));
  // A restored draft waits for its file list even with nothing chosen: one saved before this change chose nothing yet.
  const checkingFiles = !filesSettled && (chosenFiles.length > 0 || files.length > 0 || (Boolean(draft.recovery?.restored) && draftOpened.current));
  const unavailableFiles = filesSettled ? chosenFiles.filter((id) => !listedFiles.has(id)) : [];
  const notPartFiles = filesSettled ? files.filter((f) => !chosenSet.has(f.attachment_id)) : [];
  // While a sent message is being checked, files it used up are no longer listed; that holds nothing.
  const filesHeld = !draft.pending && (checkingFiles || unavailableFiles.length > 0 || notPartFiles.length > 0);
  const outgoingFiles = files.filter((f) => chosenSet.has(f.attachment_id));
  // After a restore, read the list again once nothing is being preserved; only a read after this one counts.
  const refreshFiles = attachments.refresh;
  const filesReady = attachments.ready, filesBusy = attachments.busy;
  useEffect(() => {
    if (!relist.current || !filesReady || filesBusy) return;
    relist.current = false; restoreMark.current = listReadsNow.current;
    refreshFiles().catch(() => {});   // a failure shows as the list's error, with Try again
  });
  // What the draft carries now, kept in step synchronously, so several files picked at once can't pass the cap. The cap
  // counts every file the draft holds, chosen or listed, as the server counts its active files.
  const chosenNow = useRef(null), listedNow = useRef([]);
  chosenNow.current = chosenFiles;
  listedNow.current = files.map((f) => f.attachment_id);
  const draftHolds = () => new Set([...chosenNow.current, ...listedNow.current]).size;
  const forgetChosenFile = (id) => {
    chosenNow.current = chosenNow.current.filter((x) => x !== id);
    setForm((current) => ({ ...current, draft_attachment_ids: (current.draft_attachment_ids || []).filter((x) => x !== id) }));
  };
  // The cap is checked again here: a copy restored while the file was being preserved may already hold 20. A file it
  // refuses stays in the draft, shown as not part of the message.
  const chooseFile = (id) => {
    if (!chosenNow.current.includes(id) && chosenNow.current.length >= MAX_DRAFT_FILES) return false;
    chosenNow.current = [...chosenNow.current.filter((x) => x !== id), id];
    setForm((current) => {
      const list = current.draft_attachment_ids || [];
      if (!list.includes(id) && list.length >= MAX_DRAFT_FILES) return current;
      return { ...current, draft_attachment_ids: [...list.filter((x) => x !== id), id] };
    });
    return true;
  };
  // The Add and Remove buttons go once used, so focus moves to the files panel instead of falling to the page.
  const filesPanel = useRef(null);
  const keepFocus = () => filesPanel.current?.focus();
  const addFile = async (file) => {
    if (draftHolds() >= MAX_DRAFT_FILES) throw new Error("A message can carry at most 20 files.");
    const added = await attachments.preserve(file);
    if (!chooseFile(added.attachment_id)) throw new Error("A message can carry at most 20 files.");   // one notice, and the pick stops
  };
  const removeFile = (id) => attachments.remove(id).then(() => forgetChosenFile(id)).catch((error) => toast.error(error.message));
  // O2: a drafted message joins the compose box only while no send is held (its input stays exactly as sent),
  // adds to what is already written, and sets the subject only when it is empty. Recipients are never touched.
  const held = useRef(false);
  held.current = Boolean(sending || draft.pending);
  const fillFromDraft = values => {
    if (held.current) return false;
    setForm(current => ({ ...current,
      subject: current.subject.trim() ? current.subject : (values.subject || current.subject),
      body: values.body ? (current.body.trim() ? `${current.body.trimEnd()}\n\n${values.body}` : values.body) : current.body }));
    return true;
  };

  const requestContext = draft.requestContext;
  const load = useCallback(() => {
    const version = generation.current;
    if (locked.current) return Promise.resolve();
    const read = ++latestRead.current;
    const current = () => version === generation.current && read === latestRead.current;
    const failed = () => setListState(state => ["ready", "stale", "refreshing"].includes(state) ? "stale" : "error");
    return api.get("/messages", view ? { ...requestContext, params: { view } } : requestContext).then(r => {
      if (!current()) return;
      if (!Array.isArray(r.data)) { failed(); return; }   // an answer that isn't a list is no proof the inbox is empty
      setMessages(r.data);
      // FF-28-R001 Unread: when this list was read, so Mark all as read covers only what it could show.
      setUnreadAsOf(view === "unread" ? r.headers?.["x-unread-as-of"] || null : null);
      setListState("ready");
    }, (err) => {
      if (!current()) return;
      // FF-28-R001 Unread: a 404 for Unread means it isn't offered now (a switch went off); Retry can't change that.
      if (view === "unread" && err?.response?.status === 404) { setMessages([]); setListState("unavailable"); return; }
      failed();
    });
  }, [requestContext, view]);
  useEffect(() => { load(); }, [load]);
  // Focus moves to the inbox heading here too: a click doesn't always focus the button (Safari, iOS, voice control).
  const retry = () => { setListState(state => state === "stale" ? "refreshing" : "loading"); inboxHeading.current?.focus(); load(); };
  // Retry's button goes once a read starts or another read clears the failure; if it had focus, focus moves to the inbox
  // heading instead of falling to the page.
  useEffect(() => {
    if (retryFocused.current && listState !== "error" && listState !== "stale") { retryFocused.current = false; inboxHeading.current?.focus(); }
  }, [listState]);
  const listStatus = { loading: "Loading messages…", refreshing: "Refreshing messages…", locked: "Messages are hidden while this session is locked.",
    unavailable: UNREAD_UNAVAILABLE }[listState] || "";
  // After an acknowledgment or a correction, the open conversation reads again too.
  const reload = useCallback(() => { setRefresh(n => n + 1); return load(); }, [load]);

  const send = async (e) => {
    e?.preventDefault();
    if (sending) return;
    if (draft.pending) return draft.check();
    if (!form.subject.trim() || !form.body.trim()) { toast.error("Add a subject and message before sending."); return false; }
    if (filesHeld || choosingCopy) return false;   // the notice by the files says why
    setBlocked(null); setUploading(true);
    const version = generation.current;
    const current = () => version === generation.current;
    try {
      await draft.recovery.preserve({ form, pendingCreate: null });
      if (!current()) return;
      const attachment_ids = [];
      for (const file of outgoingFiles) {
        const prepared = await attachments.messageAttachment(file.attachment_id);
        if (!current()) return;
        attachment_ids.push(prepared.attachment_id);
      }
      uploaded.current = attachment_ids;
      return await draft.submit();
    } catch (err) {
      if (current()) toast.error("Attachment preparation did not finish. Your private text and preserved files remain held; review the status before sending.");
    } finally { if (current()) setUploading(false); }
  };

  const acknowledge = async (m) => {
    const version = generation.current;
    // Names the wording on screen, so a correction since this list loaded is refused rather than acknowledged unread.
    try { await api.post(`/messages/${m.id}/read`, { expected_version: m.correction_version || 1 }, draft.requestContext); if (version === generation.current) reload(); }
    catch (err) {
      if (version !== generation.current) return;
      toast.error(err?.response?.data?.detail || "Could not acknowledge.");
      if (err?.response?.status === 409) reload();
    }
  };
  const openAttachment = async (m, a) => {
    const version = generation.current;
    try { const r = await api.get(`/messages/${m.id}/attachments/${a.id}/download`, { ...draft.requestContext, responseType: "blob" });
      if (version !== generation.current) return;
      if (r.data?.url) window.open(r.data.url, "_blank", "noopener");
      else if (r.data.type?.includes("application/json")) window.open(JSON.parse(await r.data.text()).url, "_blank", "noopener");
      else { const url = URL.createObjectURL(r.data); const link = document.createElement("a"); link.href = url; link.download = a.filename; link.click(); URL.revokeObjectURL(url); } }
    catch (err) { if (version === generation.current) toast.error(err?.response?.data?.detail || "Could not open the attachment."); }
  };
  const mine = (m) => m.from_user_id === user?.id;
  // FF-28-R011: an acknowledgment of an earlier wording does not count for the corrected one.
  const ackedVersion = (r) => r.version || 1;
  const ackedByMe = (m) => (m.read_by || []).some((r) => r.user_id === user?.id && ackedVersion(r) >= (m.correction_version || 1));
  const readLabel = (m, r) => ackedVersion(r) < (m.correction_version || 1) ? `${r.name} (an earlier version)` : r.name;
  // FF-28-R009 PR 1 (dormant): the server sends opened_by only while opens are recorded. The conversation view posts
  // the reader's first open of each wording on screen, once per page. A refusal (4xx) isn't tried again on this page;
  // an open that failed otherwise is, on the next read.
  const openedHere = useRef(new Set());
  const recordOpens = (shown) => {
    const posts = [];
    for (const m of shown) {
      const wording = m.correction_version || 1, key = `${m.id}:${wording}`;
      if (!Array.isArray(m.opened_by) || mine(m) || openedHere.current.has(key)) continue;
      if (m.opened_by.some((r) => r.user_id === user?.id && ackedVersion(r) >= wording)) continue;
      let path;
      try { path = `/messages/${encodeURIComponent(m.id)}/opened`; } catch { continue; }   // an id that can't be sent
      openedHere.current.add(key);
      posts.push(api.post(path, { expected_version: wording }, requestContext).then(() => true, (err) => {
        const status = err?.response?.status; if (!(status >= 400 && status < 500)) openedHere.current.delete(key); return false;
      }));
    }
    // FF-28-R001 Unread: once this conversation's opens are recorded, Unread is read again, once (lib/messageViews afterOpens).
    // Only while this page is still the one shown: leaving it (or a lock) bumps the generation.
    const version = generation.current;
    if (view === "unread" && posts.length) afterOpens(posts, () => { if (version === generation.current) load(); });
  };

  const renderMessage = (m, scope = "") => (
    <div key={`${scope}${m.id}`} className="py-4 hairline min-w-0 break-words" data-testid={`${scope}message-row-${m.id}`}>
      <div className="flex items-center justify-between gap-2 mb-1">
        <div className="text-equine-ink min-w-0">{m.subject}</div>
        <span className="shrink-0"><StatusPill tone="neutral">{m.visibility.replace('_', ' ')}</StatusPill></span>
      </div>
      <div className="text-sm text-equine-inkMuted">From {typeof m.from_name === "string" && m.from_name.trim() ? m.from_name.trim() : "Member"} · {fmtDate(m.created_at)}</div>
      {/* FF-28-R001 Unread: an open is recorded only in the conversation, so each unread message links there. */}
      {view === "unread" && scope === "" && (
        <Link to={`/messaging/unread?${new URLSearchParams({ conversation: m.id })}`} aria-label={`Open conversation: ${(typeof m.subject === "string" && m.subject.trim()) || "no subject"}`}
          className="inline-flex items-center min-h-[44px] text-sm underline">Open conversation</Link>
      )}
      <div className="text-equine-ink text-[15px] mt-2">{m.body}</div>
      <SharedListingCard value={m.shared_listing} testid={`${scope}message-shared-listing-${m.id}`} />
      {/* FF-14-R010 (b): a family's question about one lesson is answered from the Lessons page, never replied to here.
          The server says so only while this reader can still answer it there. */}
      {m.lesson_question_open === true && (
        <p className="mt-2 text-sm text-equine-ink" data-testid={`${scope}message-lesson-question-${m.id}`}>
          Answer this question under Lesson Questions on your {inRouter ? <Link className="underline" to="/lessons">Lessons</Link> : "Lessons"} page.</p>
      )}
      <CorrectionLineage versions={m.correction_versions} correctedAt={m.corrected_at} formatTime={fmtDate} testId={`${scope}message-lineage-${m.id}`} />
      {correcting === `${scope}${m.id}` && <MessageCorrectionEditor message={m} post={(path, body) => api.post(path, body, draft.requestContext)}
        onSaved={() => { setCorrecting(null); reload(); }} onStale={reload} onCancel={() => setCorrecting(null)} />}
      {(m.attachments || []).length > 0 && (
        <div className="mt-2 flex flex-wrap gap-2" data-testid={`${scope}message-attachments-${m.id}`}>
          {/* FF-31-R002 PR C: a withheld file is named in words only, with nothing to open. */}
          {m.attachments.map((a) => a.withheld
            ? <span key={a.id} data-testid={`${scope}message-attachment-withheld-${a.id}`} className="min-w-0 max-w-full break-words text-sm px-2 py-1 rounded border border-equine-inkMuted/15 text-equine-ink">File withheld</span>
            : <button key={a.id} type="button" onClick={() => openAttachment(m, a)} data-testid={`${scope}message-attachment-${a.id}`} className="min-w-0 max-w-full break-words text-left text-sm px-2 py-1 rounded border border-equine-inkMuted/15 text-equine-ink underline">{a.filename}</button>)}
        </div>
      )}
      {m.acknowledgment_required === true && (
        <div className="mt-2 text-sm text-equine-ink" data-testid={`${scope}message-ack-requested-${m.id}`}>Acknowledgment requested</div>
      )}
      {Array.isArray(m.opened_by) && (
        <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`${scope}message-opened-by-${m.id}`}>
          {m.opened_by.length > 0 ? `Opened by ${m.opened_by.map((r) => readLabel(m, r)).join(", ")}` : mine(m) ? "Not yet opened" : ""}
        </div>
      )}
      <div className="mt-2 flex items-center justify-between gap-3 flex-wrap">
        <div className="min-w-0 max-w-full break-words text-sm text-equine-inkMuted" data-testid={`${scope}message-read-by-${m.id}`}>
          {(m.read_by || []).length > 0 ? `Acknowledged by ${m.read_by.map((r) => readLabel(m, r)).join(", ")}` : mine(m) ? "Not yet acknowledged" : ""}
        </div>
        {!mine(m) && !ackedByMe(m) && <button type="button" onClick={() => acknowledge(m)} data-testid={`${scope}message-ack-${m.id}`} className="btn-secondary text-sm !py-1.5 !px-3">Acknowledge</button>}
        {!mine(m) && ackedByMe(m) && <span className="text-sm text-equine-ink" data-testid={`${scope}message-acked-${m.id}`}>Acknowledged</span>}
        {m.can_correct === true && correcting !== `${scope}${m.id}` && <button type="button" onClick={() => setCorrecting(`${scope}${m.id}`)} data-testid={`${scope}message-correct-${m.id}`} className="btn-secondary text-sm !py-1.5 !px-3">Correct</button>}
      </div>
      {(mine(m) || OUTCOME_READERS.includes(user?.role)) && <MessageOutcomes messageId={m.id} requestContext={draft.requestContext} testId={`${scope}message-outcomes-${m.id}`} />}
    </div>
  );

  return (
    <div data-testid="messaging-page">
      <PageHeader eyebrow="Communication" title={view === "unread" ? "Unread Messages" : "Messaging"}
        subtitle={view === "unread" ? "Messages sent to you that you haven't opened." : "Internal messages and announcements with role-based visibility."} />
      {inRouter && <ShareFromLink onShare={setShared} clear={clearShare} />}
      {inRouter && <OpenConversation requestContext={requestContext} refresh={refresh} sealed={sealed} renderMessage={renderMessage} onShown={recordOpens} generation={generation} view={view} />}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-1 min-w-0">
          <h2 className="font-display text-2xl mb-4">New Message</h2>
          <CommunicationDraftStatus draft={statusDraft} />
          {attachments.error && <p role="alert">{attachments.error}</p>}
          <form onSubmit={send} className="space-y-3" data-testid="message-form">
            <fieldset disabled={sending || draft.pending} className="space-y-3">
            <MessageCareRecipients form={form} onChange={change => setForm(current => ({ ...current, ...change }))} requestContext={draft.requestContext} disabled={sending || draft.pending} enabled={draft.recovery.ready} refreshKey={recipientRefresh} onReady={setRecipientsReady} />
            <OwnerMessageDraft horseId={form.horse_id} fill={fillFromDraft} />
            <label htmlFor={`${fieldId}-subject`} className="block text-sm text-equine-inkMuted">Subject</label>
            <input id={`${fieldId}-subject`} ref={subjectField} required value={form.subject} onChange={(e) => { const subject = e.target.value; setForm((current) => ({ ...current, subject })); }} placeholder="Subject" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none" />
            <label htmlFor={`${fieldId}-body`} className="block text-sm text-equine-inkMuted">Message</label>
            <textarea id={`${fieldId}-body`} required value={form.body} onChange={(e) => { const body = e.target.value; setForm((current) => ({ ...current, body })); }} placeholder="Message…" rows={5} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none" />
            {shared && <SharedListingDraft shared={shared} disabled={sending || draft.pending} testid="message-shared-listing-draft"
              onRemove={() => { setShared(null); setClearShare(n => n + 1); }} />}
            <label htmlFor={`${fieldId}-visibility`} className="block text-sm text-equine-inkMuted">Visibility</label>
            <select id={`${fieldId}-visibility`} value={form.visibility} onChange={(e) => { const visibility = e.target.value; setForm((current) => ({ ...current, visibility })); }} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none">
              <option value="staff_only">Staff Only</option>
              <option value="owner_visible">Owner Visible</option>
              <option value="parent_visible">Parent Visible</option>
              <option value="admin_only">Admin Only</option>
            </select>
            <label className="block text-sm text-equine-inkMuted">Attachments (PDF, JPEG, PNG)
              <input type="file" multiple accept="application/pdf,image/jpeg,image/png" disabled={!filesSettled || attachments.busy} onChange={async (e) => { const selected = Array.from(e.target.files || []); e.target.value = ""; for (const file of selected) { try { await addFile(file); } catch (error) { toast.error(error.message); break; } } }} className="block text-sm mt-1" data-testid="message-attachments" />
            </label>
            <div ref={filesPanel} tabIndex={-1} role="group" aria-label="Files for this message" className="space-y-2 focus:outline-none" data-testid="message-files">
            {files.length > 0 && <div className="text-sm text-equine-inkMuted" data-testid="message-attachment-names">{files.map((f) => filesSettled && !chosenSet.has(f.attachment_id)
              ? <div key={f.attachment_id} className="break-words">{f.name} · Not part of this message
                  <button type="button" className="ml-2 underline" disabled={sending || attachments.busy} onClick={() => {
                    if (chosenNow.current.length >= MAX_DRAFT_FILES) { toast.error("A message can carry at most 20 files."); return; }
                    chooseFile(f.attachment_id); keepFocus(); }}>Add {f.name} to this message</button>
                  <button type="button" className="ml-2 underline" disabled={sending || attachments.busy} onClick={() => { keepFocus(); removeFile(f.attachment_id); }}>Remove {f.name}</button></div>
              : <div key={f.attachment_id}>{f.name} · {f.state === "ready" ? "Privately preserved" : "Preserved on this device; account sync pending"}{filesSettled && <button type="button" className="ml-2 underline" disabled={sending || attachments.busy} onClick={() => { keepFocus(); removeFile(f.attachment_id); }}>Remove file</button>}</div>)}</div>}
            {!filesHeld && listUnreadable && !filesSettled && (
              <div className="text-sm text-equine-ink space-y-1" data-testid="message-files-unreadable">
                <p role="status">The file list can't be read right now, so files can't be added yet.</p>
                <button type="button" className="underline" disabled={attachments.busy} onClick={() => { keepFocus(); attachments.retry(); }}>Try again</button>
              </div>
            )}
            {filesHeld && (
              <div className="text-sm text-equine-ink space-y-1" data-testid="message-attachments-unavailable">
                {!filesSettled && !filesUncheckable
                  ? <p id={`${fieldId}-files-held`} role="status">Checking the files chosen for this message…</p>
                  : <p id={`${fieldId}-files-held`} role="alert">{!filesSettled
                    ? "The files chosen for this message can't be checked right now, so it can't be sent yet."
                    : [unavailableFiles.length > 0 && `${unavailableFiles.length} ${unavailableFiles.length === 1 ? "file" : "files"} chosen for this message ${unavailableFiles.length === 1 ? "isn't" : "aren't"} available, so it can't be sent yet.`,
                       notPartFiles.length > 0 && (notPartFiles.length === 1
                         ? "1 file in this draft isn't part of the message. Add it to the message or remove it before sending."
                         : `${notPartFiles.length} files in this draft aren't part of the message. Add them to the message or remove them before sending.`)]
                      .filter(Boolean).join(" ")}</p>}
                {!filesSettled && listUnreadable && <button type="button" className="underline" disabled={attachments.busy} onClick={() => { keepFocus(); attachments.retry(); }}>Try again</button>}
                {filesSettled && unavailableFiles.map((id) => {
                  const name = fileNames.current.get(id);
                  const unnamed = unavailableFiles.filter((x) => !fileNames.current.get(x)).length;
                  const label = name ? `Remove ${name} from this message`
                    : unnamed > 1 ? `Remove unavailable file ${unavailableFiles.filter((x) => !fileNames.current.get(x)).indexOf(id) + 1} from this message`
                    : "Remove the unavailable file from this message";
                  return <div key={id} className="break-words">{name || "A chosen file"} isn't available here. It may have been removed or already sent, your access may have changed, or it may still be saving from another device.{" "}
                    <button type="button" className="underline" onClick={() => { forgetChosenFile(id); keepFocus(); }}>{label}</button></div>;
                })}
                {filesSettled && unavailableFiles.length > 0 && <button type="button" className="underline" disabled={attachments.busy} onClick={() => { keepFocus(); attachments.refresh().catch(() => {}); }}>Check again</button>}
              </div>
            )}
            </div>
            </fieldset>
            <p className="text-sm">Message text and selected file bytes are privately recoverable. Restoring them does not send the message.</p>
            {choosingCopy && !filesHeld && <p id={`${fieldId}-copy`} role="status" className="text-sm">Opening the chosen copy…</p>}
            <button className="btn-primary w-full disabled:opacity-50" disabled={sending || attachments.busy || filesHeld || choosingCopy} aria-describedby={filesHeld ? `${fieldId}-files-held` : choosingCopy ? `${fieldId}-copy` : undefined} data-testid="message-send">{sending ? "Sending…" : draft.pending ? "Check message" : "Send"}</button>
          </form>
          {blocked && (
            <div role="alert" data-testid="message-blocked-notice" className="mt-4 rounded-lg border border-equine-clay/40 bg-equine-clay/10 p-3 text-sm space-y-1.5">
              <div className="font-medium text-equine-ink">{blocked.title}</div>
              <div className="text-equine-inkMuted">{blocked.why}</div>
              <div className="text-equine-ink">{blocked.how_to_resolve}</div>
              {Array.isArray(blocked.students) && blocked.students.length > 0 && (
                <ul className="list-disc pl-5 text-equine-inkMuted" data-testid="message-blocked-students">
                  {blocked.students.map((st) => <li key={st.id}>{st.display_name}</li>)}
                </ul>
              )}
              <div className="text-sm text-equine-inkMuted">This notice is also in your inbox.</div>
              <button type="button" className="text-sm underline" onClick={() => setBlocked(null)} data-testid="message-blocked-dismiss">Dismiss</button>
            </div>
          )}
        </Card>

        <Card className="lg:col-span-2 min-w-0" data-testid="messaging-inbox">
          <h2 ref={inboxHeading} tabIndex={-1} className="font-display text-2xl mb-4 focus:outline-none">Inbox</h2>
          {/* Always on the page, so what is written into it is announced. */}
          <p role="status" className="text-sm text-equine-inkMuted mb-3 empty:mb-0">{listStatus}</p>
          {/* FF-28-R001 Unread, section 2 of #1701 comment 7667143793: on the page in Unread, so what it says stays. */}
          {view === "unread" && <MarkAllRead request={requestContext} show={["ready", "stale", "refreshing"].includes(listState) && messages.length > 0}
            asOf={unreadAsOf} onMarked={load} focusAfter={inboxHeading} />}
          {(listState === "error" || listState === "stale") && (
            <div role="alert" className="text-sm text-equine-ink mb-3 flex flex-wrap items-center gap-3">
              <span>{listState === "error" ? LIST_FAILED : LIST_STALE}</span>
              <button type="button" onClick={retry} onFocus={() => { retryFocused.current = true; }} onBlur={() => { retryFocused.current = false; }} className="btn-secondary text-sm !py-1.5 !px-3">Retry</button>
            </div>
          )}
          {["ready", "stale", "refreshing"].includes(listState) && messages.length === 0 && (
            <div className="text-sm text-equine-ink flex flex-wrap items-center gap-3">
              <span>{view === "unread" ? "No unread messages." : "No messages yet."}</span>
              <button type="button" onClick={() => subjectField.current?.focus()} disabled={sending || draft.pending} className="btn-secondary text-sm !py-1.5 !px-3 disabled:opacity-50 disabled:cursor-not-allowed">Write a message</button>
            </div>
          )}
          {messages.map((m) => renderMessage(m))}
        </Card>
      </div>
    </div>
  );
}
