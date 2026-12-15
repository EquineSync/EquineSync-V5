import React, { useCallback, useEffect, useRef, useState } from "react";
import { Inbox } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { Card, StatusPill } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { refusal } from "../../lib/providerVisits";
import { LOCATION_LABEL, PROVIDER_STATUS, WAITING, priceLabel, requestTitle, unclear } from "../../lib/providerServiceMenu";

// FF-46-R002: the service requests a provider has received (core/provider_service_menu.py). The provider accepts or
// declines each waiting one, with a note the client reads; a decline needs one. Accepting books nothing and charges
// nothing. Every route is 404 while PROVIDER_FEATURES omits `service_menu`, so the card shows only after its own read
// has answered.
const ROUTE = "/service-provider/service-requests";
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";

export default function ProviderServiceRequestsCard() {
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [notes, setNotes] = useState({});
  const [busy, setBusy] = useState(null);       // the id of the request being decided
  const [notice, setNotice] = useState(null);   // { id, text }
  const gate = useRef(false);   // one decision at a time: a double click sends once
  const loaded = useRef(false);
  // Reads can answer out of order: "Try again" reads the list whenever it is pressed, and a decision reads it once it
  // is saved. So each read takes a number, and only the latest one's answer or failure is used.
  const listRead = useRef(0);
  const { capture, requestConfig } = useOperationalContext(() => {
    setItems(null); setNotes({}); setNotice(null); setBusy(null); gate.current = false; loaded.current = false;
  });

  const load = useCallback(async () => {
    const current = capture();
    const read = listRead.current + 1;
    listRead.current = read;
    const latest = () => current() && listRead.current === read;
    try {
      const { data } = await api.get(ROUTE, requestConfig);
      if (!latest()) return;
      loaded.current = true;
      setItems(Array.isArray(data?.items) ? data.items : []); setFailed(false);
    } catch (error) {
      if (!latest()) return;
      if ([403, 404].includes(error?.response?.status)) { loaded.current = false; setItems(null); return; }   // off, or not a provider
      if (loaded.current) setFailed(true);   // a failed first load says nothing about the switch, so the card stays away
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const decide = async (row, decision) => {
    if (gate.current) return;
    gate.current = true;
    const current = capture();
    const note = (notes[row.id] || "").trim();
    setBusy(row.id); setNotice(null);
    try {
      await api.post(`${ROUTE}/${encodeURIComponent(row.id)}/decision`, { decision, note: note || null }, requestConfig);
      if (!current()) return;
      setNotes((before) => ({ ...before, [row.id]: "" }));
      toast.success(decision === "accept" ? "Accepted. The client sees your answer." : "Declined. The client sees your reason.");
      await load();
    } catch (error) {
      if (!current()) return;
      if (unclear(error)) {
        setNotice({ id: row.id, text: "We couldn't confirm your answer was saved. Check this request below before answering again." });
        await load();
      } else {
        setNotice({ id: row.id, text: refusal(error, "Your answer could not be saved. Try again.") });
        if ([404, 409].includes(error?.response?.status)) await load();   // it changed: show what is true now
      }
    } finally {
      gate.current = false;
      if (current()) setBusy(null);
    }
  };

  if (items === null) return null;
  // Waiting requests first, each group newest first as the server sends them.
  const ordered = [...items.filter((row) => row.status === WAITING), ...items.filter((row) => row.status !== WAITING)];
  return (
    <Card hover={false} className="mb-10" data-testid="provider-service-requests">
      <div className="flex items-center gap-2 mb-2">
        <Inbox className="w-4 h-4 text-equine-lilac" />
        <h2 className="font-display text-2xl text-equine-ink">Service requests</h2>
      </div>
      <p className="text-sm text-equine-inkMuted mb-5">
        Requests from horse owners, or a minor owner&apos;s guardian, for a service on your menu, or a custom request. Accept or decline each one: the client reads your note, and a decline needs one. Accepting doesn&apos;t book a visit or charge anything.
      </p>
      {failed && (
        <p className="text-sm text-equine-clay mb-4" data-testid="provider-service-requests-failed">
          Your service requests could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button>
        </p>
      )}
      {items.length === 0 && !failed && (
        <p className="text-sm text-equine-inkMuted" data-testid="provider-service-requests-empty">No service requests have come in yet.</p>
      )}
      <ul className="space-y-3">
        {ordered.map((row) => {
          const [tone, label] = PROVIDER_STATUS[row.status] || ["neutral", row.status];
          const offered = row.service;
          const note = notes[row.id] || "";
          return (
            <li key={row.id} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`provider-service-request-${row.id}`}>
              <div className="flex items-center justify-between gap-3 flex-wrap">
                <div className="text-sm text-equine-ink break-words min-w-0">{requestTitle(row)}{!offered && <span className="text-equine-inkMuted"> (custom request)</span>}</div>
                <StatusPill tone={tone}>{label}</StatusPill>
              </div>
              <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
                {[row.horse_name, row.requester_name ? `from ${row.requester_name}` : null, row.created_at ? `sent ${fmtDate(row.created_at)}` : null].filter(Boolean).join(" · ")}
              </div>
              {offered && (
                <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
                  As offered: {[LOCATION_LABEL[offered.location_type] || offered.location_type, priceLabel(offered), offered.terms_version ? `terms version ${offered.terms_version}` : null].filter(Boolean).join(" · ")}
                </div>
              )}
              {row.details && <p className="text-[12.5px] text-equine-ink mt-1 whitespace-pre-wrap break-words">{row.details}</p>}
              {row.decision?.note && (
                <p className="text-[12.5px] text-equine-inkMuted mt-1 break-words">Your note: {row.decision.note}</p>
              )}
              {row.status === WAITING && (
                <div className="mt-2 grid gap-2" data-testid={`provider-service-request-answer-${row.id}`}>
                  <label className="text-[12.5px] text-equine-inkMuted">Note to the client (needed to decline)
                    <textarea className={FIELD} rows={2} maxLength={2000} disabled={busy !== null} value={note}
                      onChange={(event) => setNotes((before) => ({ ...before, [row.id]: event.target.value }))} data-testid={`provider-service-request-note-${row.id}`} />
                  </label>
                  <div className="flex gap-3 flex-wrap">
                    <button type="button" className="btn-primary text-[12px]" disabled={busy !== null} onClick={() => decide(row, "accept")} data-testid={`provider-service-request-accept-${row.id}`}>
                      {busy === row.id ? "Saving..." : "Accept"}
                    </button>
                    <button type="button" className="btn-secondary text-[12px]" disabled={busy !== null || !note.trim()} onClick={() => decide(row, "decline")} data-testid={`provider-service-request-decline-${row.id}`}>
                      Decline
                    </button>
                  </div>
                </div>
              )}
              {notice?.id === row.id && <p className="text-sm text-equine-clay mt-2" role="status" data-testid={`provider-service-request-notice-${row.id}`}>{notice.text}</p>}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
