import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtDateTime } from "../lib/api";
import { Card } from "./Primitives";
import CalendarImportPreview, { CalendarTrainerSelect, ImportResults, summarizeImport } from "./CalendarImportPreview";

const CONNECTIONS = "/calendar-import/connections";
const linkPath = id => `${CONNECTIONS}/${encodeURIComponent(id)}`;
// The public connection ID survives a replacement and is present on legacy summaries too.
const connectionLabel = connection => `${connection.label} · ${connection.id}`;
const SAVED = "Calendar link saved.";
const statusWords = { saved: "Saved", ready: "Last fetch succeeded", unavailable: "Last fetch failed" };

function errorWords(error, action) {
  const status = error?.response?.status;
  const code = error?.response?.data?.detail?.code;
  if (code === "calendar_link_barn_limit") return "This barn has 10 saved calendar connections. Disconnect an unused link or try again later.";
  if (code === "calendar_link_fetch_limit") return "This connection has reached its hourly fetch limit. Try again later.";
  if (status === 503) return "Private calendar links are temporarily unavailable. Try again later.";
  if (status === 429) return "The calendar link limit has been reached. Try again later.";
  if (status === 403 || status === 404) return "This calendar connection is no longer available to you.";
  if (code === "calendar_link_unreadable") return "This saved link could not be read. Replace it or disconnect it.";
  if (action === "commit" && status === 409) return "The calendar or connection changed. Preview again and select the events to import.";
  if (action === "commit") return "The import could not be confirmed. Check the schedule, then preview again.";
  if (status === 422 && (action === "save" || action === "replace")) return "Enter a private HTTPS calendar link and choose a current trainer.";
  if (action === "preview") return "The calendar could not be read. Retry the preview, replace the link, or disconnect it.";
  if (action === "disconnect") return "The disconnect could not be confirmed. Check the connection and try again.";
  return "The link could not be saved. Check the calendar address and try again.";
}

function ConfirmDisconnect({ label, onConfirm, onCancel }) {
  return <div className="mt-3 space-y-2">
    <p>Disconnect {label}? Previously imported lessons and training stay on the schedule.</p>
    <button type="button" className="btn-secondary mr-2" onClick={onConfirm}>Confirm disconnect</button>
    <button type="button" className="btn-secondary" onClick={onCancel}>Keep link</button>
  </div>;
}

export function RemovableCalendarLinks({ scope: { capture, requestConfig } }) {
  const [choices, setChoices] = useState([]);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [listFailed, setListFailed] = useState(false);
  const [notice, setNotice] = useState("");
  const refresh = useCallback(async () => {
    const current = capture();
    if (!current()) return;
    setBusy(true);
    try {
      const { data } = await api.get("/calendar-import/removable-connections", requestConfig);
      if (!current()) return;
      if (!Array.isArray(data?.connections) || !data.connections.every(link =>
        typeof link?.id === "string" && link.id && link.label === "Private calendar")) throw new Error();
      setChoices(data.connections.map(({ id, label }) => ({ id, label })));
      setListFailed(false);
    } catch (error) {
      if (!current()) return;
      setChoices([]);
      setListFailed(![401, 403, 404].includes(error?.response?.status));
    } finally {
      if (current()) setBusy(false);
    }
  }, [capture, requestConfig]);
  useEffect(() => { refresh(); }, [refresh]);

  const disconnect = async () => {
    const current = capture();
    if (!current() || busy || !choices.some(({ id }) => id === selected)) return;
    setBusy(true);
    setSelected(null);
    try {
      const { data } = await api.delete(linkPath(selected), requestConfig);
      if (!current()) return;
      if (data?.disconnected !== true) throw new Error();
      setNotice("Calendar link disconnected.");
    } catch (error) {
      if (!current()) return;
      setChoices([]);
      setNotice([403, 404].includes(error?.response?.status) ? "This calendar connection is no longer available."
        : "The disconnect could not be confirmed. Check the connection list before trying again.");
    }
    await refresh();
  };

  if (!choices.length && !notice && !listFailed) return null;
  return <section className="sentry-block mb-6" aria-label="Saved calendar connections" data-sentry-block>
    <Card hover={false}>
      <h2 className="font-display text-2xl mb-3">Saved calendar connections</h2>
      <fieldset disabled={busy}>
        {choices.map(connection => {
          const label = connectionLabel(connection);
          return <div key={connection.id} role="group" aria-label={label} className="mt-3">
            <h3 className="font-semibold break-words">{label}</h3>
            {selected === connection.id
              ? <ConfirmDisconnect label={label} onConfirm={disconnect} onCancel={() => setSelected(null)} />
              : <button type="button" className="btn-secondary" onClick={() => {
                  setSelected(connection.id); setNotice("");
                }}>Disconnect</button>}
          </div>;
        })}
        {listFailed && <button type="button" className="btn-secondary" onClick={refresh}>Retry connection list</button>}
      </fieldset>
      {notice && <p className="text-sm" role="status">{notice}</p>}
    </Card>
  </section>;
}

function LinkForm({ replacement = false, trainers, target, onTargetChange, disabled, onSave }) {
  const input = useRef(null);
  const [filled, setFilled] = useState(false);
  const save = event => {
    event.preventDefault();
    if (!filled || disabled || (trainers && !trainers.some(trainer => trainer.id === target))) return;
    const url = input.current.value.trim();
    input.current.value = "";
    setFilled(false);
    if (url) onSave(url, target);
  };
  return <form onSubmit={save} autoComplete="off" className="mt-3 space-y-2">
    {trainers && <CalendarTrainerSelect label="Trainer for this calendar" people={trainers} value={target} onChange={onTargetChange} />}
    <label className="block text-sm">{replacement ? "Replacement calendar link" : "Private calendar link"}
      <input className="input mt-1" type="password" ref={input} autoComplete="off" spellCheck={false} autoCapitalize="none"
        onChange={e => setFilled(Boolean(e.target.value.trim()))} />
    </label>
    <button className="btn-secondary" type="submit" disabled={disabled || !filled || (trainers && !trainers.some(person => person.id === target))}>
      {replacement ? "Save replacement" : "Save link"}
    </button>
  </form>;
}

export default function CalendarLinks({ scope, user, trainers, staff, onImported, onMutationPending, onTargetRefused, onUnconfirmed }) {
  const { capture, requestConfig } = scope;
  const [listing, setListing] = useState(null);
  const [checkingList, setCheckingList] = useState(false);
  const [retryList, setRetryList] = useState(false);
  const [action, setAction] = useState(null);
  const [newTarget, setNewTarget] = useState("");
  const [preview, setPreview] = useState(null);
  const [notice, setNotice] = useState("");
  const [outcome, setOutcome] = useState(null);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    const current = capture();
    const turn = ++generation.current;
    setCheckingList(true);
    let available = null;
    let temporary = false;
    try {
      const { data } = await api.get(CONNECTIONS, requestConfig);
      if (Array.isArray(data?.connections) && typeof data.can_supply === "boolean") available = data;
    } catch (error) {
      const status = error?.response?.status;
      temporary = !status || status >= 500 || status === 408 || status === 429;
    }
    if (!current() || generation.current !== turn) return;
    setListing(available); setRetryList(temporary);
    setCheckingList(false);
    if (!temporary) {
      // A successful refresh can also withdraw access to a single connection.
      const mayUse = id => available?.connections.some(link => link.id === id && link.can_use === true);
      setPreview(last => last && mayUse(last.id) ? last : null);
      setOutcome(last => {
        if (!available || !last) return null;
        return last.acknowledged || mayUse(last.id) ? last : { acknowledged: true };
      });
      if (!available) { setAction(null); setNotice(""); }
    }
  }, [capture, requestConfig]);
  useEffect(() => { refresh(); }, [refresh]);

  const run = async (kind, call, done) => {
    const current = capture();
    if (!current() || sending.current) return;
    sending.current = true;
    const writes = kind !== "preview";
    if (writes) onMutationPending?.(true);
    setBusy(true);
    setOutcome(null);
    setPreview(null);
    setNotice("");
    try {
      const { data } = await call();
      if (current()) done(data);
    } catch (error) {
      if (current()) {
        if (kind === "commit") onUnconfirmed?.();
        if (kind === "save" && trainers && error?.response?.status === 422 &&
            error.response.data?.detail?.code === "calendar_link_invalid_target") {
          setNewTarget("");
          onTargetRefused?.();
          setNotice("Choose a current trainer and enter the private link again.");
        } else {
          setNotice(errorWords(error, kind));
        }
      }
    } finally {
      if (current()) {
        if (kind === "commit") onImported?.();
        await refresh();
        if (current()) {
          sending.current = false;
          setBusy(false);
          if (writes) onMutationPending?.(false);
        }
      }
    }
  };
  const chooseAction = (kind, id) => { setAction({ kind, id }); setOutcome(null); setPreview(null); setNotice(""); };
  const save = (url, target, id) => run(id ? "replace" : "save",
    () => id ? api.put(linkPath(id), { url }, requestConfig)
      : api.post(CONNECTIONS, { trainer_user_id: target || user.id, url }, requestConfig),
    data => { setAction({ kind: "saved", id: data?.id || id }); setNotice(SAVED); });
  const disconnect = id => run("disconnect", () => api.delete(linkPath(id), requestConfig),
    () => { setAction(null); setNotice("Calendar link disconnected."); });
  const read = id => run("preview", () => api.post(linkPath(id) + "/preview", {}, requestConfig), data => {
    setAction(null);
    if (!Array.isArray(data?.rows) || typeof data.receipt !== "string" || !data.receipt) {
      setNotice("The preview could not be confirmed. Try Preview again.");
      return;
    }
    setPreview({ id, data });
  });
  const confirm = (id, rows) => {
    if (preview?.id !== id || !rows.length) return;
    const receipt = preview.data.receipt;
    run("commit", () => api.post(linkPath(id) + "/commit", { receipt, rows }, requestConfig), data => {
      if (!Array.isArray(data?.results)) {
        onUnconfirmed?.();
        setNotice("Check the schedule, then preview again to confirm the result.");
        return;
      }
      setOutcome({ id, ...summarizeImport(preview.data, data.results) });
    });
  };

  if (!listing) {
    if (!retryList) return null;
    return <section aria-label="Private calendar links">
      {notice && <p role="status">{notice}</p>}
      {outcome?.rows && !checkingList && <p role="status">{outcome.created} imported. {outcome.rows.length - outcome.created} not imported.</p>}
      <p className="text-sm mb-2">The connection list could not be refreshed.</p>
      <button type="button" disabled={busy || checkingList} className="btn-secondary" onClick={refresh}>Retry connection list</button>
    </section>;
  }
  const saved = notice === SAVED && listing.connections.find(link => link.id === action?.id && link.can_use === true);
  const showDetails = !checkingList && !busy;
  return <section aria-label="Private calendar links">
      <fieldset disabled={busy} className="min-w-0">
        {listing.can_supply && <LinkForm trainers={trainers} target={newTarget} onTargetChange={setNewTarget}
          disabled={busy} onSave={(url, target) => save(url, target)} />}
        {!listing.can_supply && listing.connections.length === 0 && <p className="text-sm">No saved calendar links.</p>}
        {listing.connections.map(connection => {
          const id = connection.id;
          const target = (trainers || staff).find(person => person.id === connection.trainer_user_id);
          const label = connectionLabel(connection);
          const heading = `calendar-connection-${id}`;
          return <div key={id} role="group" aria-labelledby={heading} className="mt-4 border-t border-equine-cloud pt-4">
            <h3 id={heading} className="font-semibold break-words">{label}{target?.full_name && ` · ${target.full_name}`}</h3>
            <p className="text-sm text-equine-inkMuted">Supplied by {connection.supplier_name} · {statusWords[connection.status] || "Saved"}
              {connection.last_fetched_at && ` · Last successful fetch ${fmtDateTime(connection.last_fetched_at)}`}</p>
            <div className="flex flex-wrap gap-2 mt-2">
              {connection.can_use === true && <>
                <button type="button" className="btn-secondary" onClick={() => read(id)}>Preview</button>
                <button type="button" className="btn-secondary" onClick={() => chooseAction("replace", id)}>Replace link</button>
              </>}
              {connection.can_disconnect === true &&
                <button type="button" className="btn-secondary" onClick={() => chooseAction("disconnect", id)}>Disconnect</button>}
            </div>
            {connection.can_use === true && action?.kind === "replace" && action.id === id &&
              <LinkForm replacement disabled={busy} onSave={url => save(url, null, id)} />}
            {connection.can_disconnect === true && action?.kind === "disconnect" && action.id === id &&
              <ConfirmDisconnect label={label} onConfirm={() => disconnect(id)} onCancel={() => setAction(null)} />}
            {showDetails && connection.can_use === true && outcome?.rows && outcome.id === id && <ImportResults outcome={outcome} />}
            {showDetails && connection.can_use === true && preview?.id === id && <CalendarImportPreview preview={preview.data}
              busy={busy} sourceLabel={label} onConfirm={rows => confirm(id, rows)} />}
          </div>;
        })}
      </fieldset>
      {showDetails && outcome?.acknowledged && <p className="mt-2 text-sm" role="status">Import request completed. Check Lessons and Training Sessions.</p>}
      {busy && <p className="mt-2 text-sm" role="status">Working…</p>}
      {notice && <p className="mt-2 text-sm" role="status">{notice}{saved && ` ${connectionLabel(saved)}`}</p>}
  </section>;
}
