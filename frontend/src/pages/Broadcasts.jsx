import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader } from "../components/Primitives";

// FF-28-R006 and R007: what a broadcast's recipient and a reply's handler read. Every route answers 404 unless
// COMMS_FEATURES names broadcasts, and the backend decides who may read: these pages only show what it returns.
const UNAVAILABLE = "This broadcast is not available.";
const newRequestId = () => `br_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`;

const detailOf = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
};

function ReplyBox({ label, post, onPosted }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // One id per message: a retry after a lost answer adds nothing.
  const requestId = useRef(newRequestId());
  const send = async e => {
    e.preventDefault();
    if (busy || !text.trim()) return;
    setBusy(true); setError(null);
    try {
      onPosted(await post(text.trim(), requestId.current));
      requestId.current = newRequestId();
      setText("");
    } catch (err) {
      setError(detailOf(err, "Your reply was not sent. Try again."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={send} className="mt-5" data-testid="broadcast-reply">
      <label className="block text-sm font-semibold" htmlFor="broadcast-reply-body">{label}</label>
      <textarea id="broadcast-reply-body" className="input w-full mt-2" rows={4} maxLength={5000} value={text}
        onChange={e => setText(e.target.value)} />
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
          <div className="font-semibold">{m.author_name || "EquineSync"}</div>
          <div className="text-xs">{fmtDate(m.created_at)}</div>
          <p className="whitespace-pre-wrap mt-2">{m.body}</p>
        </li>
      ))}
    </ol>
  );
}

// The Messages page's way in. Only people with a broadcast see it, so it adds nothing with the switch off.
export function BroadcastsLink() {
  const [count, setCount] = useState(0);
  useEffect(() => {
    let live = true;
    api.get("/broadcasts/received").then(r => { if (live) setCount((r.data || []).length); }).catch(() => {});
    return () => { live = false; };
  }, []);
  if (!count) return null;
  return <p className="mb-4"><Link className="underline min-h-11 inline-block" to="/broadcasts/received">Broadcasts from your barn ({count})</Link></p>;
}

export function BroadcastsReceived() {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/broadcasts/received").then(r => { if (live) setRows(r.data || []); })
      .catch(() => { if (live) setError("Broadcasts could not be loaded. Try again later."); });
    return () => { live = false; };
  }, []);
  return (
    <div>
      <PageHeader eyebrow="Messages" title="Broadcasts" subtitle="Sent to you by your barn. Replies are private to the barn." />
      {error && <p role="alert">{error}</p>}
      {rows && !rows.length && <Empty>No broadcasts yet.</Empty>}
      {rows && rows.length > 0 && (
        <ul className="space-y-3" data-testid="broadcasts-received">
          {rows.map(row => (
            <li key={row.id}>
              <Card>
                <Link className="font-semibold underline" to={`/broadcasts/received/${row.id}`}>{row.subject}</Link>
                <div className="text-xs mt-1">{row.sender_name} · {fmtDate(row.sent_at)}{row.read_at ? "" : " · New"}</div>
              </Card>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function BroadcastReceived() {
  const { broadcastId } = useParams();
  const [view, setView] = useState(null);
  const [thread, setThread] = useState(null);
  const [error, setError] = useState(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      const { data } = await api.get(`/broadcasts/received/${broadcastId}`);
      setView(data);
      // An earlier reply is shown with the broadcast. Losing it never hides the broadcast.
      const list = await api.get("/broadcast-threads", { params: { broadcast_id: broadcastId } }).catch(() => ({ data: [] }));
      const first = (list.data || [])[0];
      if (first) setThread((await api.get(`/broadcast-threads/${first.id}`).catch(() => ({ data: null }))).data);
    } catch (err) {
      setError(err?.response?.status === 404 ? UNAVAILABLE : "This broadcast could not be loaded. Try again later.");
    }
  }, [broadcastId]);
  useEffect(() => { load(); }, [load]);
  if (error) return <div><PageHeader eyebrow="Messages" title="Broadcast" /><p role="alert">{error}</p></div>;
  if (!view) return null;
  return (
    <div>
      <PageHeader eyebrow="Messages" title={view.subject} subtitle={`${view.sender_name || "Your barn"} · ${fmtDate(view.sent_at)}`} />
      <Card><p className="whitespace-pre-wrap break-words" data-testid="broadcast-body">{view.body}</p></Card>
      <p className="text-sm mt-4">Your reply goes only to the barn. Other people who received this do not see it.</p>
      {thread && <Messages thread={thread} />}
      <ReplyBox label="Reply privately"
        post={async (body, request_id) => (await api.post(`/broadcasts/received/${broadcastId}/replies`, { body, request_id })).data}
        onPosted={setThread} />
      <p className="mt-6"><Link className="underline" to="/broadcasts/received">All broadcasts</Link></p>
    </div>
  );
}

export function BroadcastThread() {
  const { threadId } = useParams();
  const [thread, setThread] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let live = true;
    api.get(`/broadcast-threads/${threadId}`).then(r => { if (live) setThread(r.data); })
      .catch(err => { if (live) setError(err?.response?.status === 404 ? UNAVAILABLE : "This conversation could not be loaded. Try again later."); });
    return () => { live = false; };
  }, [threadId]);
  if (error) return <div><PageHeader eyebrow="Messages" title="Broadcast reply" /><p role="alert">{error}</p></div>;
  if (!thread) return null;
  return (
    <div>
      <PageHeader eyebrow="Messages" title={thread.subject || "Broadcast reply"} subtitle="A private reply to a broadcast." />
      <Messages thread={thread} />
      <ReplyBox label="Reply"
        post={async (body, request_id) => (await api.post(`/broadcast-threads/${threadId}/messages`, { body, request_id })).data}
        onPosted={setThread} />
    </div>
  );
}
