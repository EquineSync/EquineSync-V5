import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, Empty, PageHeader } from "../components/Primitives";
import { OPERATIONAL_MESSAGING_ROLES } from "../lib/participantInbox";

// FF-28-R006 and R007: what a broadcast's recipient and a reply's handler read. Every route answers 404 unless
// COMMS_FEATURES names broadcasts, and the backend decides who may read: these pages only show what it returns.
const UNAVAILABLE = "This broadcast is not available.";
export const BROADCAST_SENDER_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];
export const newRequestId = () => `br_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`;

// A refusal in the backend's own words: a plain detail, or a { message, hint } one (a minor's contact rules). Only those
// two fields are shown: such a detail also carries ids.
export const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.message) return detail.hint ? `${detail.message} ${detail.hint}` : detail.message;
  return fallback;
};
export const loadFailure = (err, fallback) => (err?.response?.status === 404 ? UNAVAILABLE : refusal(err, fallback));

function ReplyBox({ label, post, onPosted }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // One id per message: resending the same text after a lost answer adds nothing, and changed text is a new message
  // (the backend refuses one id with two bodies).
  const requestId = useRef(newRequestId());
  const attempted = useRef(null);
  const edit = value => {
    if (attempted.current !== null && value.trim() !== attempted.current) {
      requestId.current = newRequestId();
      attempted.current = null;
    }
    setText(value);
  };
  const send = async e => {
    e.preventDefault();
    const body = text.trim();
    if (busy || !body) return;
    setBusy(true); setError(null);
    attempted.current = body;
    try {
      onPosted(await post(body, requestId.current));
      requestId.current = newRequestId();
      attempted.current = null;
      setText("");
    } catch (err) {
      setError(refusal(err, "Your reply was not sent. Try again."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={send} className="mt-5" data-testid="broadcast-reply">
      <label className="block text-sm font-semibold" htmlFor="broadcast-reply-body">{label}</label>
      <textarea id="broadcast-reply-body" className="input-field w-full mt-2" rows={4} maxLength={5000} value={text}
        readOnly={busy} onChange={e => edit(e.target.value)} />
      {error && <p role="alert" className="text-sm mt-2">{error}</p>}
      <button type="submit" className="btn-primary min-h-11 mt-3" disabled={busy || !text.trim()}>{busy ? "Sending" : "Send reply"}</button>
    </form>
  );
}

function Messages({ thread }) {
  return (
    <ol className="space-y-3 mt-4" data-testid="broadcast-thread-messages">
      {thread.messages.map(m => (
        <li key={m.id} className="border rounded-lg p-4 break-words">
          <div className="font-semibold">{m.author_name || "Name not recorded"}</div>
          <div className="text-xs">{fmtDate(m.created_at)}</div>
          <p className="whitespace-pre-wrap mt-2">{m.body}</p>
        </li>
      ))}
    </ol>
  );
}

// The Messages page's way in. Links show only once a route answers, so they add nothing with the switch off.
export function BroadcastsLink() {
  const { user } = useAuth();
  const [count, setCount] = useState(0);
  const [handled, setHandled] = useState(null);
  const role = user?.role;
  useEffect(() => {
    let live = true;
    api.get("/broadcasts/received").then(r => { if (live) setCount((r.data?.broadcasts || []).length); }).catch(() => {});
    if (OPERATIONAL_MESSAGING_ROLES.includes(role)) {
      api.get("/broadcasts/sent").then(r => { if (live) setHandled((r.data?.broadcasts || []).length); }).catch(() => {});
    }
    return () => { live = false; };
  }, [role]);
  const staffLink = handled !== null && (BROADCAST_SENDER_ROLES.includes(role) ? "Send a broadcast" : handled > 0 && "Broadcasts you handle");
  if (!count && !staffLink) return null;
  return (
    <p className="mb-4 flex flex-wrap gap-x-6">
      {staffLink && <Link className="underline min-h-11 inline-flex items-center" to="/broadcasts">{staffLink}</Link>}
      {count > 0 && <Link className="underline min-h-11 inline-flex items-center" to="/broadcasts/received">Broadcasts from your barn ({count})</Link>}
    </p>
  );
}

export function BroadcastsReceived() {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/broadcasts/received").then(r => { if (live) setRows(r.data?.broadcasts || []); })
      .catch(err => { if (live) setError(loadFailure(err, "Broadcasts could not be loaded. Try again later.")); });
    return () => { live = false; };
  }, []);
  return (
    <div className="break-words [overflow-wrap:anywhere]">
      <PageHeader eyebrow="Messages" title="Broadcasts" subtitle="Sent to you by your barn. Your replies go to the barn, and to a guardian if your account has one." />
      {error && <p role="alert">{error}</p>}
      {!rows && !error && <p>Loading…</p>}
      {rows && !rows.length && <Empty>No broadcasts yet.</Empty>}
      {rows && rows.length > 0 && (
        <ul className="space-y-3" data-testid="broadcasts-received">
          {rows.map(row => (
            <li key={row.id}>
              <Card>
                <Link className="font-semibold underline min-h-11 inline-flex items-center" to={`/broadcasts/received/${row.id}`}>{row.subject}</Link>
                <div className="text-xs mt-1">{row.sender_name} · {fmtDate(row.sent_at)}{row.read_at ? "" : " · New"}</div>
              </Card>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ReceivedPage({ broadcastId }) {
  const { user } = useAuth();
  const [view, setView] = useState(null);
  const [thread, setThread] = useState(null);
  const [error, setError] = useState(null);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const { data } = await api.get(`/broadcasts/received/${broadcastId}`);
      if (!live.current) return;
      setView(data);
      // The reader's own reply is shown with the broadcast. Losing it never hides the broadcast. The list also holds
      // threads they read as a guardian or a handler, so only their own counts.
      const list = await api.get("/broadcast-threads", { params: { broadcast_id: broadcastId } }).catch(() => null);
      const own = (list?.data?.threads || []).find(row => row.client_user_id === user?.id);
      if (!own) return;
      const detail = await api.get(`/broadcast-threads/${own.id}`).catch(() => null);
      if (live.current && detail) setThread(detail.data);
    } catch (err) {
      if (live.current) setError(loadFailure(err, "This broadcast could not be loaded. Try again later."));
    }
  }, [broadcastId, user?.id]);
  useEffect(() => {
    live.current = true;
    load();
    return () => { live.current = false; };
  }, [load]);
  if (error) return <div><PageHeader eyebrow="Messages" title="Broadcast" /><p role="alert">{error}</p></div>;
  if (!view) return <p>Loading…</p>;
  return (
    <div className="break-words [overflow-wrap:anywhere]">
      <PageHeader eyebrow="Messages" title={view.subject} subtitle={`${view.sender_name || "Your barn"} · ${fmtDate(view.sent_at)}`} />
      <Card><p className="whitespace-pre-wrap break-words" data-testid="broadcast-body">{view.body}</p></Card>
      <p className="text-sm mt-4">Your reply goes to the barn, and to a guardian if your account has one. Other people who received this do not see it.</p>
      {thread && <Messages thread={thread} />}
      <ReplyBox label="Reply privately"
        post={async (body, request_id) => (await api.post(`/broadcasts/received/${broadcastId}/replies`, { body, request_id })).data}
        onPosted={setThread} />
      <p className="mt-6"><Link className="underline min-h-11 inline-flex items-center" to="/broadcasts/received">All broadcasts</Link></p>
    </div>
  );
}

// A bell notice navigates within the same route: a fresh page per id, so nothing of the last one stays on screen, a late
// answer for it is dropped, and a draft never carries across to someone else's thread.
export function BroadcastReceived() {
  const { broadcastId } = useParams();
  return <ReceivedPage key={broadcastId} broadcastId={broadcastId} />;
}

function ThreadPage({ threadId }) {
  const [thread, setThread] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let live = true;
    api.get(`/broadcast-threads/${threadId}`).then(r => { if (live) setThread(r.data); })
      .catch(err => { if (live) setError(loadFailure(err, "This conversation could not be loaded. Try again later.")); });
    return () => { live = false; };
  }, [threadId]);
  if (error) return <div><PageHeader eyebrow="Messages" title="Broadcast reply" /><p role="alert">{error}</p></div>;
  if (!thread) return <p>Loading…</p>;
  return (
    <div className="break-words [overflow-wrap:anywhere]">
      <PageHeader eyebrow="Messages" title={thread.subject || "Broadcast reply"} subtitle="A private reply to a broadcast." />
      <Messages thread={thread} />
      <ReplyBox label="Reply"
        post={async (body, request_id) => (await api.post(`/broadcast-threads/${threadId}/messages`, { body, request_id })).data}
        onPosted={setThread} />
    </div>
  );
}

export function BroadcastThread() {
  const { threadId } = useParams();
  return <ThreadPage key={threadId} threadId={threadId} />;
}
