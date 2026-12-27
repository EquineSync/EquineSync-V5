import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn, SESSION_INVALIDATED_EVENT } from "../lib/api";
import { afterOpens } from "../lib/messageViews";
import { sealRecovery } from "../lib/recoveryLifecycle";
import { createDraftJournal } from "../lib/protectedDraftJournal";
import { Card, PageHeader } from "../components/Primitives";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import useParticipantReply from "../hooks/useParticipantReply";
import { CorrectionLineage } from "../components/MessageCorrection";
import OwnerConversationStart from "../components/OwnerConversationStart";
import SharedListingCard from "../features/directory/SharedListing";
import MarkAllRead from "../components/MarkAllRead";
import { BLOCK_EXPLAINED, BLOCKED_PEOPLE_PATH } from "../components/BlockedPeopleCard";
import { OPENS_NOTE } from "../lib/messageOpens";
import { conversationHref, conversationTarget, currentConversation, currentInbox, inboxError, messageTime, replyDrafts } from "../lib/participantInbox";

// `view` (FF-28-R001 Unread): "unread" reads the inbox as Unread, only conversations with a message this reader was sent
// and hasn't opened.
export default function ParticipantInbox({ view } = {}) {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  return <InboxWorkspace key={JSON.stringify([user?.id, barn, user?.role, view])} user={user} barn={barn} view={view} />;
}
function InboxWorkspace({ user, barn, view }) {
  const location = useLocation(), target = conversationTarget(location.search);
  const request = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barn }), [user?.id, barn]);
  const [list, setList] = useState({ state: "loading", items: [], next_cursor: null, error: "" });
  const listEpoch = useRef(0);
  // FF-28-R001 Unread: an open recorded after this page has gone reads nothing (closing a conversation is not leaving).
  const shown = useRef(true);
  useEffect(() => { shown.current = true; return () => { shown.current = false; }; }, []);
  const listHeading = useRef(null);
  const load = useCallback(async (cursor = null) => {
    const epoch = ++listEpoch.current;
    setList(old => ({ ...old, state: "loading", items: cursor ? old.items : [], error: "" }));
    try {
      const { data } = await api.get("/messages/inbox", { ...request, params: { limit: 25, ...(view ? { view } : {}), ...(cursor ? { cursor } : {}) } });
      const result = currentInbox(data, barn);
      if (epoch !== listEpoch.current) return;
      // FF-28-R001 Unread: Mark all as read keeps the first page's read time, the list as first read.
      setList(old => ({ ...result, items: cursor ? [...new Map([...old.items, ...result.items].map(item => [item.conversation_id, item])).values()] : result.items, error: "",
        unread_as_of: cursor ? old.unread_as_of : result.unread_as_of }));
    } catch (e) {
      if (epoch !== listEpoch.current) return;
      // FF-28-R001 Unread: a 404 for Unread means it isn't offered now (a switch went off), not that access was lost.
      if (view === "unread" && e?.response?.status === 404) {
        setList({ state: "unavailable", items: [], next_cursor: null, error: "" });
        return;
      }
      if ([403, 404].includes(e?.response?.status)) sealRecovery();
      setList({ state: "error", items: [], next_cursor: null, error: inboxError(e) });
    }
  }, [request, barn, view]);
  useEffect(() => {
    load();
    const invalidate = () => { listEpoch.current += 1; setList({ state: "error", items: [], next_cursor: null, error: "Confirm your current session before opening Messages." }); };
    const resume = () => { if (document.visibilityState !== "hidden") load(); };
    window.addEventListener(SESSION_INVALIDATED_EVENT, invalidate);
    window.addEventListener("focus", resume); document.addEventListener("visibilitychange", resume);
    return () => { listEpoch.current += 1; window.removeEventListener(SESSION_INVALIDATED_EVENT, invalidate); window.removeEventListener("focus", resume); document.removeEventListener("visibilitychange", resume); };
  }, [load]);
  return <div data-testid="participant-inbox">
    <PageHeader eyebrow="Communication" title={view === "unread" ? "Unread Messages" : "Messages"}
      subtitle={view === "unread" ? "Conversations with a message sent to you that you haven't opened." : "Conversations available to your account in this facility."} />
    {target.invalid ? <Card><p role="alert">This conversation link is unavailable. Return to Messages to choose a current conversation.</p><Link className="btn-secondary inline-flex min-h-11 items-center" to={view === "unread" ? "/messaging/unread" : "/messaging"}>Return to Messages</Link></Card> : <div className="grid gap-6 lg:grid-cols-[minmax(220px,1fr)_minmax(0,2fr)]">
      <Card className={target.root ? "hidden lg:block" : ""}>
        {user?.role === "horse_owner" && <OwnerConversationStart request={request} onStarted={() => load()} />}
        <h2 ref={listHeading} tabIndex={-1} className="font-display text-2xl focus:outline-none">Conversations</h2>
        {/* FF-28-R001 Unread, section 2 of #1701 comment 7667143793: offered while the list shows something, or has older
            conversations still to check. */}
        {view === "unread" && <MarkAllRead request={request} show={list.items.length > 0 || (list.state === "partial_page" && Boolean(list.next_cursor))}
          asOf={list.unread_as_of} onMarked={() => load()} focusAfter={listHeading} settled={!["loading", "error"].includes(list.state)} />}
        {list.state === "loading" && <p role="status">Loading Messages…</p>}
        {/* FF-28-R001 Unread: on the page before any answer, so a 404 is announced; no Retry, which can't change it. */}
        {view === "unread" && <p role="status" className="empty:hidden">{list.state === "unavailable" ? "Unread messages aren't available now. Open All Messages from the menu." : ""}</p>}
        {list.state === "error" && <><p role="alert">{list.error}</p><button className="btn-secondary min-h-11 mt-3" onClick={() => load()}>Retry Messages</button></>}
        {list.state === "context_required" && <p>Choose an authorized facility or program using your profile menu to view its conversations. No private workspace conversations are available here.</p>}
        {list.state === "empty" && !list.items.length && <p>{view === "unread" ? "No unread conversations." : "No authorized conversations in this context yet."}</p>}
        {list.state === "partial_page" && !list.items.length && <p>{view === "unread"
          ? "None of the conversations checked so far are unread. Show more to check older ones."
          : "More records need to be checked before an available conversation can be shown."}</p>}
        <ul className="space-y-3 mt-3">{list.items.map(item => <li key={item.conversation_id}><Link to={view === "unread" ? `/messaging/unread?${new URLSearchParams({ conversation: item.conversation_id })}` : conversationHref(item.conversation_id)} className="block rounded-lg border p-3 min-h-11 break-words focus-visible:outline focus-visible:outline-2" aria-current={target.root === item.conversation_id ? "page" : undefined}>
          <span className="block font-semibold text-[color:var(--es-text)]">{item.messages[0].subject || "Conversation"}</span>
          <span className="block text-sm">{item.participants.map(p => p.is_self ? "You" : p.name).join(", ")}</span>
          <span className="block text-sm text-equine-inkMuted">{item.context.label} · {messageTime(item.messages[item.messages.length - 1].created_at)}</span>
        </Link></li>)}</ul>
        {list.next_cursor && <button className="btn-secondary min-h-11 mt-4" disabled={list.state === "loading"} onClick={() => load(list.next_cursor)}>Show more conversations</button>}
      </Card>
      {target.root ? <Conversation key={target.root} root={target.root} barn={barn} request={request} listView={view}
        onOpened={view === "unread" ? () => { if (shown.current) load(); } : undefined} /> : <Card><p>Select a conversation to read its messages.</p></Card>}
    </div>}
  </div>;
}
// The server can't see words kept only on this device: typed after a correction, or while offline. A saved reply it can't
// vouch for counts as held if this device has anything for it, or if the device can't say.
async function heldOnThisDevice(draftIds) {
  if (!draftIds.length) return { held: false, listed: [] };
  try {
    const journal = createDraftJournal(), listed = [];
    for (const id of draftIds) if ((await journal.list(id)).length) listed.push(id);
    return { held: listed.length > 0, listed };
  } catch { return { held: true, listed: [] }; }
}
async function contextualDrafts(root, request) {
  let after, found = [], held = false, cursors = new Set(), unconfirmed = [], stuck = [], otherHold = false;
  for (let page = 0; page < 20; page += 1) {
    const { data } = await api.get("/recovery-drafts", { ...request, params: { adapter: "participant_reply", subject_id: root, device_check: true, ...(after ? { after } : {}) } });
    found.push(...replyDrafts(data, root)); held = held || data.held_drafts === true;
    unconfirmed.push(...(data.unconfirmed_draft_ids || []));
    stuck.push(...(data.stuck_drafts || [])); otherHold = otherHold || data.other_hold === true;
    if (!data.has_more) {
      const here = await heldOnThisDevice(unconfirmed), hold = held || here.held;
      // Only where discarding can free the box: nothing else holds it.
      const offered = hold && !otherHold ? stuck.filter(row => row.on_server || here.listed.includes(row.draft_id)) : [];
      return { drafts: found, held: hold, stuck: offered };
    }
    if (cursors.has(data.next_after)) throw new Error("Saved reply continuation could not be verified.");
    after = data.next_after; cursors.add(after);
  }
  throw new Error("More saved replies need review before starting another reply.");
}
// FF-28-R011: a reader tells the sender they have read the corrected wording. The request names the version on screen, so
// the server refuses it if a newer correction arrived, and a retry of the same version changes nothing.
const CORRECTION_WORDS = { done: "You acknowledged this version.", prompt: "The sender will see that you acknowledged this version.", action: "Acknowledge this version" };
// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): the same, for a message the sender asked people to acknowledge.
const ASKED_WORDS = { done: "You acknowledged this message.", prompt: "The sender asked you to acknowledge this message.", action: "Acknowledge" };
function AcknowledgeCorrection({ message, request, onAcknowledged, onRefused, acknowledged = message.correction?.acknowledged, version = message.correction?.version, words = CORRECTION_WORDS }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const done = useRef(null), justDone = useRef(false), acknowledgedNow = acknowledged === true;
  useEffect(() => { if (acknowledgedNow && justDone.current) done.current?.focus(); }, [acknowledgedNow]);
  if (acknowledgedNow) return <p ref={done} tabIndex={-1} role="status" className="text-sm mt-3" data-testid={`participant-acknowledged-${message.id}`}>{words.done}</p>;
  const acknowledge = async () => {
    if (busy) return;
    setBusy(true); setError("");
    try {
      await api.post(`/messages/${encodeURIComponent(message.id)}/read`, { expected_version: version }, request);
      justDone.current = true;
      onAcknowledged(message.id);
    } catch (e) {
      const status = e?.response?.status;
      // A refusal re-reads the conversation, which shows the new wording or, with access gone, seals private text.
      if (status === 409) onRefused("This message changed. Read the current wording, then acknowledge it.");
      else if ([403, 404].includes(status)) onRefused(inboxError(e));
      // A fault or a lost answer can follow a saved write. Only a 4xx says for certain that it wasn't.
      else setError(status >= 400 && status < 500 ? "Your acknowledgment was not saved. Try again." : "We could not confirm your acknowledgment. Try again.");
    } finally {
      setBusy(false);
    }
  };
  return <div className="mt-3" data-testid={`participant-acknowledge-${message.id}`}>
    <p className="text-sm">{words.prompt}</p>
    <button type="button" className="btn-secondary min-h-11 mt-2" disabled={busy} onClick={acknowledge}>{busy ? "Saving" : words.action}</button>
    {error && <p role="alert" className="text-sm mt-2">{error}</p>}
  </div>;
}
// Founder, 4 Nov 2026: a saved reply its author can't open any more needn't hold the box for ever. Discarding is the
// server's restorable tombstone. Words only this device has stay encrypted here, and with the record discarded they hold nothing.
// The server refuses while a send from it is unresolved. A notice outlives the read that follows, so it goes to the page.
function DiscardStuckReply({ copies, onScreen, saved, request, onDiscarded, onRefused }) {
  const [asking, setAsking] = useState(false), [busy, setBusy] = useState(false);
  const name = copies.length > 1 ? "these copies" : "this copy";
  const discard = async () => {
    if (busy) return;
    setBusy(true);
    let done = 0;
    try {
      for (const copy of copies) {
        const { data } = await api.delete(`/recovery-drafts/${encodeURIComponent(copy.draft_id)}`, { ...request, params: { expected_revision: copy.revision } });
        if (data?.draft_id !== copy.draft_id || data?.discarded !== true) throw new Error("Discard was not confirmed.");
        done += 1;
      }
      onDiscarded();
    } catch (e) {
      const code = e?.response?.data?.detail?.code, status = e?.response?.status;
      const rest = done ? " Some were discarded; the others are still held." : "";
      setBusy(false);
      onRefused(code === "recovery_submission_unresolved" ? `A send from this saved reply hasn't been confirmed, so it can't be discarded.${rest}`
        : code === "recovery_conflict" ? `This saved reply changed. Check it again before discarding.${rest}`
        : status >= 400 && status < 500 ? `It couldn't be discarded.${rest}`
        : `We couldn't confirm that it was discarded. Try again.${rest}`);
    }
  };
  return <div className="mt-3" data-testid="participant-discard-stuck">
    {!asking && <button type="button" className="btn-secondary min-h-11" onClick={() => setAsking(true)}>Discard {name}</button>}
    {asking && <>
      <p className="text-sm">{onScreen ? "Copy anything you want to keep from the box below first. Discarding clears it, and you may not be able to get it back."
        : "It can't be opened here, so you won't see it first, and you may not be able to get it back."} {saved ? "You can then review your saved replies and write a new one." : "You can then write a new reply."}</p>
      <div className="flex flex-wrap gap-2 mt-2">
        <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={discard}>{busy ? "Discarding" : `Yes, discard ${name}`}</button>
        <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => setAsking(false)}>Keep it</button>
      </div>
    </>}
  </div>;
}
// FF-28-R008 (COMMS_FEATURES=contact_blocks): block the author of a message you received, from the thread. Offered only
// when the thread says so (capabilities.block: the switch is on and this is an adult's account). The server decides who
// can be blocked (POST /contact-blocks), and its words say why not.
const BLOCK_FAILED = "This person couldn't be blocked. Try again.";
// A blocked service provider's visit and invoice notices still come: they're records of the horse's care, not messages
// (POST /contact-blocks answers provider: true for a provider's own message).
const PROVIDER_STILL_TELLS = "You'll still get updates about your horse's visits and invoices.";
const BLOCK_UNCONFIRMED = "We couldn't confirm that change. Check your blocked list before trying again.";
const blockWords = e => {
  const status = e?.response?.status, detail = e?.response?.data?.detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string") return detail.message;
  if (status === 404 && (!detail || detail === "Not Found")) return "Blocking isn't available here.";
  return typeof detail === "string" ? detail : BLOCK_FAILED;
};
function BlockAuthor({ message, root, request, onBlocked, onUnconfirmed }) {
  const name = message.author.name;
  const [asking, setAsking] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const sending = useRef(false), opener = useRef(null), question = useRef(null);
  useEffect(() => { if (asking) question.current?.focus(); }, [asking]);
  if (message.author.blocked === true) return <p className="text-sm mt-3">{`You've blocked ${name}.`} <Link to={BLOCKED_PEOPLE_PATH} className="underline">See who you've blocked</Link></p>;
  const region = `block-${message.id}`;
  const cancel = () => { setAsking(false); setError(""); opener.current?.focus(); };
  const send = async () => {
    if (sending.current) return;
    sending.current = true; setBusy(true); setError("");
    try {
      const answer = await api.post("/contact-blocks", { conversation_id: root, message_id: message.id }, request);
      onBlocked(name, answer?.data?.provider === true);   // the thread is read again, and says so
    } catch (e) {
      // Not confirmed (503), no answer at all, or a server failure: the block may have been made, so the thread is
      // read again to show which (CodeRabbit on #2075). A refusal (4xx) changed nothing and says why.
      const status = e?.response?.status;
      if (!status || status >= 500) onUnconfirmed(status === 503 ? blockWords(e) : BLOCK_UNCONFIRMED);
      else setError(blockWords(e));
    } finally {
      sending.current = false; setBusy(false);
    }
  };
  return <div className="mt-3">
    <button ref={opener} type="button" className="btn-secondary min-h-11 text-sm" aria-expanded={asking} aria-controls={region}
      onClick={() => { setError(""); setAsking(true); }}>{`Block ${name}`}</button>
    {asking && <div id={region} className="mt-3 rounded-lg border p-3">
      <p ref={question} tabIndex={-1} className="text-sm">{`Block ${name}? ${BLOCK_EXPLAINED}`}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="btn-primary min-h-11" aria-disabled={busy || undefined} onClick={send}>{busy ? "Blocking…" : `Yes, block ${name}`}</button>
        <button type="button" className="btn-secondary min-h-11" onClick={cancel}>Cancel</button>
      </div>
    </div>}
    {error && <p role="alert" className="text-sm mt-2">{error}</p>}
  </div>;
}

// FF-28-R001 Unread: opened from Unread (`listView`), it goes back to Unread, and `onOpened` reads Unread again once an open
// is recorded.
function Conversation({ root, barn, request, listView, onOpened }) {
  const opened = useRef(onOpened);   // the latest, without making the read below depend on it
  opened.current = onOpened;
  const [view, setView] = useState({ phase: "loading", data: null, error: "" });
  const [reviewed, setReviewed] = useState([]);
  // Every read clears `reviewed`. This remembers what was reviewed on this page, so a read can't undo it.
  const reviewedHere = useRef(new Set());
  const markReviewed = useCallback(identity => { reviewedHere.current.add(identity); setReviewed(old => old.includes(identity) ? old : [...old, identity]); }, []);
  const [drafts, setDrafts] = useState([]), [draftError, setDraftError] = useState(""), [binding, setBinding] = useState(null), [epoch, setEpoch] = useState(0);
  const [ackNotice, setAckNotice] = useState("");
  // FF-28-R008: what a block from this thread did, kept across the read it causes, which then focuses it.
  const [blockNotice, setBlockNotice] = useState(null), keepBlockNotice = useRef(false), focusBlockNotice = useRef(false), blockNoticeRef = useRef(null);
  const [stuck, setStuck] = useState([]), [wordsInBox, setWordsInBox] = useState(false);
  const requestEpoch = useRef(0), heading = useRef(null), keepAckNotice = useRef(false), openedHere = useRef(new Set());
  const load = useCallback(async () => {
    const generation = ++requestEpoch.current;
    setReviewed([]);
    setView({ phase: "loading", data: null, error: "" });
    try {
      // Locate exact original reply bindings before requesting the final current
      // body. A committed-but-lost reply must not become a fresh-version send.
      let retained = [], held = false, recoveryUnavailable = false, stuckCopies = [];
      try { const saved = await contextualDrafts(root, request); retained = saved.drafts; held = saved.held; stuckCopies = saved.stuck; } catch { recoveryUnavailable = true; }
      const { data } = await api.get("/messages/conversation", { ...request, params: { conversation_id: root } });
      const dto = currentConversation(data, barn, root);
      if (generation !== requestEpoch.current) return;
      const parents = new Set(dto.messages.map(m => m.id));
      if (retained.some(row => !parents.has(row.record_id))) throw new Error("A saved reply belongs to unavailable conversation history.");
      // A refusal's reason stays for the read it caused, and no longer.
      if (!keepAckNotice.current) setAckNotice("");
      keepAckNotice.current = false;
      if (!keepBlockNotice.current) setBlockNotice(null);
      keepBlockNotice.current = false;
      setStuck(stuckCopies); setDrafts(retained); setDraftError(held ? "A retained reply needs current access or source review. It remains private and has not been moved or deleted. A new reply is held." : recoveryUnavailable ? "Saved replies could not be checked. You can read this conversation, but a new reply is held until private recovery is available." : ""); setView({ phase: "loaded", data: dto, error: "" });
      setBinding(old => old || (!recoveryUnavailable && retained.length === 1 ? retained[0] : !held && !recoveryUnavailable && !retained.length && dto.capabilities.reply ? {
        subject_id: root, record_id: dto.messages[dto.messages.length - 1].id, source_version: dto.context_version,
      } : null));
      // FF-28-R009 PR 1 (dormant): once shown, the reader's first open of each message they didn't send and haven't
      // opened in this wording (`opened`), once per page. A refusal (4xx) isn't tried again on this page; an open that
      // failed otherwise is, on the next read. It never acknowledges, and nothing on screen waits for it.
      const posts = [];
      if (dto.capabilities.record_open === true) for (const m of dto.messages) {
        const wording = m.correction?.version || 1, key = `${m.id}:${wording}`;
        if (m.author.is_self || m.opened === true || openedHere.current.has(key)) continue;
        let path;
        try { path = `/messages/${encodeURIComponent(m.id)}/opened`; } catch { continue; }   // an id that can't be sent
        openedHere.current.add(key);
        posts.push(api.post(path, { expected_version: wording }, request).then(() => true, e => {
          const status = e?.response?.status; if (!(status >= 400 && status < 500)) openedHere.current.delete(key); return false;
        }));
      }
      // FF-28-R001 Unread: once this conversation's opens are recorded, Unread is read again, once (lib/messageViews afterOpens).
      if (posts.length && opened.current) afterOpens(posts, () => opened.current?.());
    } catch (e) {
      if (generation !== requestEpoch.current) return;
      if ([403, 404].includes(e?.response?.status)) { sealRecovery(); setBinding(null); }
      keepAckNotice.current = false;
      // What a block did stays until a read shows it: Retry brings it, with focus (CodeRabbit on #2075).
      setView({ phase: "error", data: null, error: inboxError(e) });
    }
  }, [root, request, barn]);
  useEffect(() => {
    load();
    const invalidate = () => { requestEpoch.current += 1; setView({ phase: "error", data: null, error: "Confirm your current session before reopening this conversation." }); };
    const resume = () => { if (document.visibilityState !== "hidden") load(); };
    window.addEventListener(SESSION_INVALIDATED_EVENT, invalidate);window.addEventListener("focus", resume);document.addEventListener("visibilitychange", resume);
    return () => { requestEpoch.current += 1; window.removeEventListener(SESSION_INVALIDATED_EVENT, invalidate);window.removeEventListener("focus", resume);document.removeEventListener("visibilitychange", resume); };
  }, [load]);
  useEffect(() => { if (view.phase === "loaded") heading.current?.focus(); }, [view.phase]);
  // After the read a block caused, however quickly it answered (a read can land without the page ever showing it
  // loading), focus moves to what the block did. Declared after the heading's, so it is the one that holds.
  useEffect(() => {
    if (view.phase === "loaded" && focusBlockNotice.current) { focusBlockNotice.current = false; blockNoticeRef.current?.focus(); }
  }, [view]);
  const completed = () => { setBinding(null); setEpoch(n => n + 1); load(); };
  // Shown in place: a full read would move focus and briefly take a reply in progress off the screen.
  // A corrected message keeps its acknowledgment on the correction; one the sender asked about (FF-28-R009 PR 2), on its own.
  const acknowledged = id => { setAckNotice(""); setView(old => old.data ? { ...old, data: { ...old.data, messages: old.data.messages.map(m => m.id !== id ? m
    : m.correction ? { ...m, correction: { ...m.correction, acknowledged: true } }
    : m.acknowledgment ? { ...m, acknowledgment: { ...m.acknowledgment, acknowledged: true } } : m) } } : old); };
  const discarded = () => { setBinding(null); setEpoch(n => n + 1); load(); };
  const acknowledgmentRefused = text => { keepAckNotice.current = true; setAckNotice(text); load(); };
  const blockSaid = (words, ok) => { keepBlockNotice.current = true; focusBlockNotice.current = true; setBlockNotice({ words, ok }); load(); };
  const current = view.phase === "loaded", dto = view.data;
  const mayDiscard = stuck.length > 0 && dto?.capabilities.reply === true;
  // The conversation changed under an empty reply box. Nothing is kept by staying on the old version, so it moves on.
  const latestMessage = dto?.messages[dto.messages.length - 1]?.id, latestVersion = dto?.context_version;
  const rebind = useCallback(() => setBinding({ subject_id: root, record_id: latestMessage, source_version: latestVersion }), [root, latestMessage, latestVersion]);
  const allCompletedReviewed = drafts.length > 0 && drafts.every(row => row.completed_reply === true && reviewed.includes(savedIdentity(row)));
  return <Card className="min-w-0" data-testid="participant-conversation">
    <Link to={listView === "unread" ? "/messaging/unread" : "/messaging"} className="inline-flex min-h-11 items-center underline">
      {listView === "unread" ? "Back to Unread Messages" : "Back to Messages"}</Link>
    {view.phase === "loading" && <p role="status">Checking current conversation…</p>}
    {view.phase === "error" && <><p role="alert">{view.error}</p><button className="btn-secondary min-h-11" onClick={load}>Retry conversation</button></>}
    {current && <>
      <h2 ref={heading} tabIndex={-1} className="font-display text-2xl">{dto.messages[0].subject || "Conversation"}</h2>
      <p className="text-sm mt-2">{dto.context.label} · {dto.participants.map(p => p.is_self ? "You" : p.name).join(", ")}</p>
      {dto.capabilities.record_open === true && <p className="text-sm mt-2" data-testid="participant-opens-note">{OPENS_NOTE}</p>}
      {ackNotice && <p role="status" className="text-sm mt-3">{ackNotice}</p>}
      {blockNotice && <p ref={blockNoticeRef} tabIndex={-1} role={blockNotice.ok ? "status" : "alert"} className="text-sm mt-3">{blockNotice.words}{" "}<Link to={BLOCKED_PEOPLE_PATH} className="underline">See who you've blocked</Link></p>}
      <ol className="space-y-4 my-5">{dto.messages.map(m => <li key={m.id} className="border rounded-lg p-4 break-words">
        <div className="font-semibold">{m.author.is_self ? "You" : m.author.name}</div><div className="text-sm">{messageTime(m.created_at)} · Saved in this conversation</div>
        <p className="whitespace-pre-wrap mt-3 text-[color:var(--es-text)]">{m.body}</p>
        <SharedListingCard value={m.shared_listing} testid={`participant-shared-listing-${m.id}`} />
        {m.correction && <CorrectionLineage versions={m.correction.versions} correctedAt={m.correction.corrected_at} formatTime={messageTime} testId={`participant-lineage-${m.id}`} />}
        {m.correction && !m.author.is_self && (dto.capabilities.acknowledge === true || m.correction.acknowledged === true) && <AcknowledgeCorrection message={m} request={request} onAcknowledged={acknowledged} onRefused={acknowledgmentRefused} />}
        {!m.correction && m.acknowledgment?.requested === true && !m.author.is_self && (dto.capabilities.acknowledge === true || m.acknowledgment.acknowledged === true) && <AcknowledgeCorrection message={m} request={request} onAcknowledged={acknowledged} onRefused={acknowledgmentRefused} acknowledged={m.acknowledgment.acknowledged} version={1} words={ASKED_WORDS} />}
        {dto.capabilities.block === true && !m.author.is_self && <BlockAuthor message={m} root={root} request={request} onBlocked={(who, provider) => blockSaid(provider ? `You blocked ${who}. ${PROVIDER_STILL_TELLS}` : `You blocked ${who}.`, true)} onUnconfirmed={words => blockSaid(words, false)} />}
        {m.attachments.length > 0 && <div className="text-sm mt-3">Attachments: {m.attachments.map(a => a.withheld ? "File withheld" : a.filename).join(", ")}. Downloads are not available in this view.</div>}
      </li>)}</ol>
      {draftError && <><p role="alert">{draftError}</p><button className="btn-secondary min-h-11" onClick={load}>Retry saved reply check</button>{mayDiscard && <DiscardStuckReply key={stuck.map(copy => `${copy.draft_id}:${copy.revision}`).join()} copies={stuck} onScreen={wordsInBox} saved={drafts.length > 0} request={request} onDiscarded={discarded} onRefused={acknowledgmentRefused} />}</>}
      {!binding && drafts.length > 1 && <div><p>Choose the saved reply you want to review. No new reply will be sent.</p>{drafts.map((row, i) => <button key={row.draft_id} className="btn-secondary min-h-11 mr-2 mt-2" onClick={() => setBinding(row)}>Continue saved reply {i + 1}</button>)}</div>}
      {!binding && !drafts.length && !dto.capabilities.reply && <p>Replies are not available for this conversation. Reading it does not acknowledge or approve anything.</p>}
    </>}
    {binding && <ReplyEditor key={`${binding.record_id}:${binding.source_version}:${epoch}`} root={root} binding={binding} readCurrent={current} copyable={mayDiscard} onWords={setWordsInBox} onEmptyAndStale={rebind}
      stale={current && !draftError && drafts.every(row => (row.completed_reply === true && reviewedHere.current.has(savedIdentity(row))) || (row.record_id === latestMessage && row.source_version === latestVersion))
        && dto.capabilities.reply === true && dto.context_version !== binding.source_version}
      canReply={current && !draftError && dto.capabilities.reply === true && dto.context_version === binding.source_version && dto.messages[dto.messages.length - 1].id === binding.record_id} onCompleted={completed} onReviewed={markReviewed} onChooseOther={drafts.length > 1 ? () => setBinding(null) : null} completedReply={binding.completed_reply === true} onNextReply={allCompletedReviewed && current && !draftError && dto.capabilities.reply ? () => { setBinding({ subject_id: root, record_id: dto.messages[dto.messages.length - 1].id, source_version: dto.context_version }); setEpoch(n => n + 1); } : null} />}
  </Card>;
}
const savedIdentity = row => JSON.stringify([row.draft_id, row.record_id, row.source_version]);
// FF-28-R010 PR 2 (live, Q31): a saved reply's kept files, listed so each can be taken off it. This form can't send
// files, so a kept file holds Send until it is removed. Removing one changes only the saved reply's own copy; it sends
// nothing. A reply whose send is still being confirmed, or that needs current conversation review, keeps its files as
// they are. Focus stays in the list, or moves to the reply once the last file is gone.
function KeptReplyFiles({ ids, removable, onRemove, reply }) {
  const buttons = useRef([]), focusAt = useRef(null);
  useEffect(() => {
    if (focusAt.current === null) return;
    const at = focusAt.current; focusAt.current = null;
    (ids.length ? buttons.current[Math.min(at, ids.length - 1)] : reply.current)?.focus();
  }, [ids, reply]);
  if (!ids.length) return null;
  const one = ids.length === 1;
  return <div className="text-sm space-y-1" data-testid="participant-reply-kept-files">
    <p role="status">{one
      ? "This saved reply keeps 1 file. Files can't be sent from this reply form, so remove it to send your reply. Removing a file sends nothing."
      : `This saved reply keeps ${ids.length} files. Files can't be sent from this reply form, so remove them to send your reply. Removing a file sends nothing.`}</p>
    <ul>{ids.map((id, i) => <li key={id}>{one ? "Kept file" : `Kept file ${i + 1}`}
      <button type="button" ref={el => { buttons.current[i] = el; }} className="btn-secondary min-h-11 ml-2" disabled={!removable}
        onClick={() => { focusAt.current = i; onRemove(id); }}>{one ? "Remove the kept file" : `Remove kept file ${i + 1}`}</button></li>)}</ul>
  </div>;
}
function ReplyEditor({ root, binding, readCurrent, stale, copyable, onWords, onEmptyAndStale, canReply, onCompleted, completedReply, onNextReply, onReviewed, onChooseOther }) {
  const draft = useParticipantReply({ root, parent: binding.record_id, sourceVersion: binding.source_version, readCurrent, canReply, onCompleted });
  const identity = savedIdentity(binding), replyBox = useRef(null);
  useEffect(() => { onWords(Boolean(draft.form.body)); return () => onWords(false); }, [draft.form.body, onWords]);
  const completedCopyReviewed = completedReply && draft.recovery.ready && draft.recovery.completionReviewed && !draft.recovery.retainedCopies && !draft.pending && !draft.form.body && !draft.form.attachment_ids.length;
  useEffect(() => { if (readCurrent && completedCopyReviewed) onReviewed(identity); }, [readCurrent, completedCopyReviewed, onReviewed, identity]);
  const nothingToKeep = draft.recovery.ready && !draft.recovery.retainedCopies && !draft.pending && !draft.busy && !draft.form.body && !draft.form.attachment_ids.length && !completedReply;
  useEffect(() => { if (readCurrent && stale && nothingToKeep) onEmptyAndStale(); }, [readCurrent, stale, nothingToKeep, onEmptyAndStale]);
  // Keep the editor instance/private pending identity during a same-root read,
  // but render no old private text until the fresh read has succeeded.
  if (!readCurrent) return null;
  return <form onSubmit={e => { e.preventDefault(); draft.submit(); }} className="space-y-3" data-testid="participant-reply-form">
    <h3 className="font-display text-xl">Reply</h3><RecoveryStatus recovery={draft.recovery} />
    {completedCopyReviewed && onNextReply && <><p>Your earlier reply is recorded. Its completed private copy has been checked on this device.</p><button type="button" className="btn-secondary min-h-11" onClick={onNextReply}>Start another reply</button></>}
    {onChooseOther && <><p>Review every saved reply before starting another. Unfinished input remains private.</p><button type="button" className="btn-secondary min-h-11" onClick={() => draft.recovery.guardLocalLeave(onChooseOther)}>Review other saved replies</button></>}
    {draft.error && <p role="alert">{draft.error}</p>}
    {draft.recorded && <p role="status">Your reply is saved in this conversation.</p>}
    {!canReply && !draft.pending && !completedCopyReviewed && <p>{completedReply
      ? "Your earlier reply is recorded. Retained private copies still need review before another reply. Reviewing them does not send anything."
      : "This saved reply needs current conversation review. It remains private; it has not been sent or moved to another message."}</p>}
    <KeptReplyFiles ids={draft.form.attachment_ids} reply={replyBox}
      removable={canReply && draft.recovery.ready && !draft.busy && !draft.pending && !draft.recorded}
      onRemove={id => draft.setForm(old => ({ ...old, attachment_ids: old.attachment_ids.filter(x => x !== id) }))} />
    <label className="block">Your reply<textarea ref={replyBox} className="block w-full rounded-lg border p-3 mt-2 text-[color:var(--es-text)] bg-equine-surface" rows={5} maxLength={4000} value={draft.form.body}
      readOnly={!canReply || !draft.recovery.ready} disabled={draft.busy || draft.pending || ((!canReply || !draft.recovery.ready) && !copyable)} onChange={e => draft.setForm(old => ({ ...old, body: e.target.value }))} /></label>
    {draft.pending ? <>
      {draft.preparation === "prepared" ? <><p role="status">No dispatch recorded in this verified journal. Your original prepared reply is retained.</p><button type="button" className="btn-primary min-h-11" disabled={draft.busy || !canReply || !draft.recovery.ready} onClick={draft.submit}>Send prepared reply</button></> : <p role="status">The original action needs confirmation. Checking it will not send another reply.</p>}
      <button type="button" className="btn-secondary min-h-11" disabled={draft.busy} onClick={draft.check}>Check original reply</button></> : canReply && <button className="btn-primary min-h-11" disabled={draft.busy || !draft.recovery.ready || !draft.form.body.trim() || draft.form.attachment_ids.length > 0 || draft.recorded}>{draft.busy ? "Saving reply…" : "Send reply"}</button>}
    <p className="text-sm">Your text is privately recoverable. Restoring a draft does not send it. Sending records a reply here; it does not confirm delivery or acknowledgment.</p>
  </form>;
}
