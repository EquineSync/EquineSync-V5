import React, { useRef, useState } from "react";
import { api, fmtDate, fmtDateTime, money } from "../lib/api";

// Typed owner care requests (FF-11-R002/R004/R007/R008), as backend/core/care_owner_requests.py returns them. Both the
// owner's Requests view and the barn's Care ledger tab show a request with these words; every route answers 404 while
// CARE_OWNER_REQUESTS_ENABLED is off.
export const KIND_LABELS = { care_change: "Care change", service: "Service", visibility: "Visibility change" };
export const STATUS_LABELS = { submitted: "Submitted", withdrawn: "Withdrawn", cancelled: "Cancelled" };
const PHASES = {
  upcoming: ["Upcoming", "The requested dates have not started."],
  in_effect: ["In effect", "Today falls within the requested dates. The request itself changes no care plan."],
  ended: ["Ended", null],   // the server's own note says what the end means
};
export const AFTERWARD_LABELS = { return_to_current: "Back to the current care", review: "The barn reviews what happens next" };
// END_REVIEW_OUTCOMES in the core.
export const END_REVIEW_OUTCOMES = { care_plan_updated: "The care plan was updated", no_change: "No change is needed" };

// In place of an owner's plain care message (GET .../owner-service-requests) that the server cleared: its row carries
// `sender_deleted_at`, and `message` holds at most the "Service type" line the owner portal wrote.
export const CARE_MESSAGE_REMOVED = "The message was removed when its sender's account was deleted.";

export const careRequestsPath = (horseId, rest = "") => `/horses/${encodeURIComponent(horseId)}/care-requests${rest}`;
export const requestPath = (horseId, rid, rest = "") => careRequestsPath(horseId, `/${encodeURIComponent(rid)}${rest}`);

// A list answer is used only when it is a list of this horse's requests; anything else is a failed read.
export const listFor = (data, horseId) => (Array.isArray(data?.items)
  && data.items.every(item => item && typeof item.id === "string" && item.horse_id === horseId) ? data.items : null);
export const isRequestFor = (request, horseId, rid = null) => Boolean(request && typeof request.id === "string"
  && request.horse_id === horseId && (rid === null || request.id === rid));

// The switch off (no route) and a reader the list refuses both answer 404: nothing new shows. Anything else failed.
export const answeredOff = error => error?.response?.status === 404;
// A refusal the server gave (it said no and stored nothing), as against an answer that never came or a server error.
export const refused = error => {
  const status = error?.response?.status;
  return Boolean(status) && status < 500 && ![408, 429].includes(status);
};
export const serverText = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  const text = typeof detail === "string" ? detail : detail?.message;
  return typeof text === "string" && text.trim() ? text : fallback;
};
// Both request_id patterns (the request's and the message's) accept this.
export const newRequestId = () => globalThis.crypto?.randomUUID?.() || `cor-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;

const Label = ({ children, testid }) => <span data-testid={testid}
  className="text-sm tracking-[0.06em] uppercase px-2 py-0.5 rounded border border-equine-inkMuted/25 text-equine-inkMuted">{children}</span>;

export function StatusLabel({ item }) {
  return <Label testid={`care-request-status-${item.id}`}>{STATUS_LABELS[item.status] || String(item.status || "Status not given")}</Label>;
}

// Reads a request's messages on demand. `scope` is the reader's useOperationalContext: an answer that arrives after the
// person, role or barn changed, or after the messages were hidden or asked for again, is not shown.
export function useRequestMessages(horseId, rid, scope) {
  const [messages, setMessages] = useState(null);
  const order = useRef(0);
  const show = async () => {
    const mine = ++order.current, current = scope.capture();
    setMessages({ state: "loading", items: [] });
    try {
      const { data } = await api.get(requestPath(horseId, rid, "/messages"), scope.requestConfig);
      if (!current() || mine !== order.current) return;
      if (!Array.isArray(data?.items)) throw new Error("The messages could not be read.");
      setMessages({ state: "shown", items: data.items });
    } catch (error) {
      if (current() && mine === order.current) setMessages({ state: "failed", items: [],
        text: refused(error) ? serverText(error, "These messages can't be read here.") : "The messages could not be loaded. Try again in a moment." });
    }
  };
  const hide = () => { order.current += 1; setMessages(null); };
  return { messages, show, hide };
}

// The request's conversation as GET .../messages returns it: the linked messages this reader sees in Messages.
export function RequestMessages({ state, viewerId }) {
  if (state.state === "loading") return <p role="status" className="text-sm">Loading messages…</p>;
  if (state.state === "failed") return <p role="alert" className="text-sm text-equine-clay">{state.text}</p>;
  if (!state.items.length) return <p className="text-sm text-equine-inkMuted">No messages about this request yet.</p>;
  return <ul className="space-y-2 text-sm" aria-label="Messages about this request">{state.items.map(m => <li key={m.id} className="border-l-2 border-equine-hairline pl-3">
    <p className="text-sm text-equine-inkMuted">{m.from_user_id === viewerId ? "You" : m.from_name || "Someone in the barn"}{m.created_at ? ` · ${fmtDateTime(m.created_at)}` : ""}</p>
    <p className="whitespace-pre-wrap break-words">{m.body}</p>
  </li>)}</ul>;
}

// `audience` is "owner" (the person who asked, or an owner a lessee's request was relayed to) or "barn". `mine` is
// whether the reader asked: an owner who reads more than their own (a co-owner who also holds a barn role) sees who did.
export default function CareOwnerRequestDetails({ item, audience = "owner", mine = true }) {
  const state = item.temporary_state;
  // A withdrawn or cancelled request is over: its dates stay as what was asked, with no phase (G-079).
  const over = item.status === "withdrawn" || item.status === "cancelled";
  const phase = state && !over ? PHASES[state.phase] : null;
  const review = state?.end_review;
  const closed = item.closed;
  const lessee = item.requested_as === "lessee";
  // The barn sees who asked; the owner side sees its own requests unnamed, and anyone else's by name.
  const who = audience === "barn" || !mine ? item.requested_by?.name : null;
  return <div className="space-y-1 text-sm" data-testid={`care-request-details-${item.id}`}>
    <div className="flex flex-wrap items-center gap-2">
      <span className="font-medium">{KIND_LABELS[item.category] || "Request"}</span>
      <StatusLabel item={item} />
      {phase && <Label testid={`care-request-phase-${item.id}`}>{phase[0]}</Label>}
      {state?.review_required && <Label testid={`care-request-review-required-${item.id}`}>Review required</Label>}
    </div>
    <p className="text-sm text-equine-inkMuted">Asked{item.created_at ? ` ${fmtDateTime(item.created_at)}` : ""}{who ? ` by ${who}` : ""}{lessee ? ", as the horse's lessee" : ""}</p>
    {item.sender_deleted && <p className="text-equine-inkMuted" data-testid={`care-request-sender-deleted-${item.id}`}>The account that sent this request was deleted. Anything they wrote on it was removed.</p>}
    {item.details && <p className="break-words whitespace-pre-wrap">{item.details}</p>}
    {item.category === "care_change" && item.duration === "ongoing" && <p>Ongoing</p>}
    {item.category === "care_change" && item.duration === "temporary" && item.temporary && <>
      <p data-testid={`care-request-dates-${item.id}`}>For set dates: {fmtDate(item.temporary.start_date)} to {fmtDate(item.temporary.end_date)}, in the time zone {item.temporary.timezone}</p>
      <p>Asked for afterward: {AFTERWARD_LABELS[item.temporary.afterward] || item.temporary.afterward}</p>
      {phase?.[1] && <p className="text-equine-inkMuted">{phase[1]}</p>}
      {state?.note && !over && <p className="text-equine-inkMuted">{state.note}</p>}
    </>}
    {item.category === "service" && item.service && <>
      {item.service.description ? <p>Service: {item.service.description}{item.service.kind === "custom" ? " (described by the person who asked)" : ""}</p>
        : <p>Service: one the person who asked described themselves</p>}
      {item.price?.state === "listed" && <p data-testid={`care-request-price-${item.id}`}>Listed price: {money(item.price.amount)}. {item.price.note}</p>}
      {item.price?.state === "not_quoted" && <p data-testid={`care-request-price-${item.id}`}>{item.price.note || "Not quoted."}</p>}
    </>}
    {item.category === "visibility" && item.visibility && <>
      {item.visibility.what && <p>What: {item.visibility.what}</p>}
      {item.visibility.with_whom && <p>With whom: {item.visibility.with_whom}</p>}
    </>}
    {(item.attachments || []).length > 0 && <p>Documents named: {item.attachments.map(a => a.title || "a document not listed for you").join(", ")}</p>}
    {review && <div className="border-l-2 border-equine-hairline pl-3" data-testid={`care-request-end-review-${item.id}`}>
      <p>{audience === "barn" && review.by?.name ? `${review.by.name} reviewed the end` : "The barn reviewed the end"}: {(END_REVIEW_OUTCOMES[review.outcome] || review.outcome || "").toLowerCase()}.</p>
      {review.note && <p className="break-words">Note: {review.note}</p>}
    </div>}
    {closed?.status === "withdrawn" && <p>Withdrawn {fmtDateTime(closed.at)}{audience === "barn" && closed.by?.name ? ` by ${closed.by.name}` : ""}.</p>}
    {closed?.status === "cancelled" && <div className="border-l-2 border-equine-hairline pl-3" data-testid={`care-request-cancelled-${item.id}`}>
      <p>{audience === "barn" && closed.by?.name ? `Cancelled by ${closed.by.name}` : "The barn cancelled this request"} {fmtDateTime(closed.at)}.</p>
      {closed.reason && <p className="break-words">Reason: {closed.reason}</p>}
    </div>}
  </div>;
}
