import React, { useCallback, useEffect, useRef, useState } from "react";
import { Card, Empty, PageHeader } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api, fmtDate } from "../lib/api";
import { ADMIN_ROLES } from "../lib/permissions";
import ServiceOpeningInquiries from "./ServiceOpeningInquiries";
import ServiceOpeningOffers from "./ServiceOpeningOffers";

export const SERVICE_OPENINGS_ROLES = [...ADMIN_ROLES, "trainer"];

const ENDPOINT = "/service-openings";
const SERVICES = { board: "Board", training: "Training", lesson: "Lesson", rehab: "Rehab", other: "Other" };
const TRAINER_SERVICES = ["training", "lesson"];
const EMPTY_FORM = { service: "", label: "", capacity: "", starts_on: "" };
const FIELD_CLASS = "w-full rounded border border-equine-hairline bg-equine-soft p-2 text-equine-ink";

function summarizeOpening(row) {
  const { id, label, service, capacity, starts_on, status, places_free } = row;
  return { id, label, service, capacity, starts_on, status, places_free };
}

export default function ServiceOpenings() {
  const { user } = useAuth() || {};
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  if (!user?.id || !SERVICE_OPENINGS_ROLES.includes(user.role) || !barn) {
    return <p role="alert">You do not have access to service openings.</p>;
  }

  return <OpeningsWorkspace key={JSON.stringify([user.id, barn, user.role, user.platform_role])} />;
}

function OpeningsWorkspace() {
  const { user, requestConfig, capture, lock, locked } = useOperationalContext();
  const [list, setList] = useState({ phase: "loading", items: [] });
  const [form, setForm] = useState(null);
  const [selectedOpening, setSelectedOpening] = useState(null);
  const [showOffers, setShowOffers] = useState(false);
  const [closing, setClosing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refreshRequired, setRefreshRequired] = useState(false);
  const readSequence = useRef(0);
  const writing = useRef(false);

  const load = useCallback(async () => {
    const current = capture();
    if (!current() || writing.current) return;
    const sequence = ++readSequence.current;
    const accepts = () => current() && sequence === readSequence.current;

    setSelectedOpening(null);
    setList({ phase: "loading", items: [] });
    setClosing(null);
    setNotice("");
    setError("");
    try {
      const { data } = await api.get(ENDPOINT, requestConfig);
      if (!accepts()) return;
      if (!Array.isArray(data?.items)) throw new Error("Unexpected service openings response");
      setList({ phase: "ready", items: data.items.map(summarizeOpening) });
      setRefreshRequired(false);
    } catch (failure) {
      if (!accepts()) return;
      const status = failure?.response?.status;
      if (status === 401 || status === 403) {
        lock();
      } else {
        setList({ phase: status === 404 ? "unavailable" : "error", items: [] });
      }
    }
  }, [capture, lock, requestConfig]);

  useEffect(() => { load(); }, [load]);

  const updateAvailability = useCallback((id, placesFree) => {
    setList(previous => ({
      ...previous, items: previous.items.map(row => row.id === id ? { ...row, places_free: placesFree } : row),
    }));
  }, []);

  const canEdit = list.phase === "ready" && !refreshRequired && !busy;
  const services = user?.role === "trainer" ? TRAINER_SERVICES : Object.keys(SERVICES);
  const setField = (event) => {
    const { name, value } = event.target;
    setForm((previous) => ({ ...previous, [name]: value }));
  };

  const write = async (path, body, successMessage, uncertaintyMessage) => {
    const current = capture();
    if (!canEdit || writing.current || !current()) return;
    writing.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const { data } = await api.post(path, body, requestConfig);
      if (!current()) return;
      if (!data?.id) throw new Error("Missing service opening response");
      const opening = summarizeOpening(data);
      setList((previous) => ({
        ...previous,
        items: path === ENDPOINT
          ? [opening, ...previous.items.filter((row) => row.id !== opening.id)]
          : previous.items.map((row) => row.id === opening.id ? opening : row),
      }));
      setForm(null);
      setClosing(null);
      setNotice(successMessage);
    } catch (failure) {
      if (!current()) return;
      const status = failure?.response?.status;
      if (status === 401 || status === 403) {
        lock();
      } else if (status === 400 || status === 422) {
        setError(operationError(failure, "Check the opening and try again."));
      } else {
        setRefreshRequired(true);
        setForm(null);
        setClosing(null);
        setError(uncertaintyMessage);
      }
    } finally {
      writing.current = false;
      if (current()) setBusy(false);
    }
  };

  const createOpening = (event) => {
    event.preventDefault();
    const capacity = Number(form.capacity);
    if (!services.includes(form.service) || !Number.isInteger(capacity) || capacity < 1 || capacity > 500) {
      setError("Choose a service and enter a whole capacity from 1 to 500.");
      return;
    }
    return write(ENDPOINT, {
      service: form.service,
      label: form.label.trim() || null,
      capacity,
      starts_on: form.starts_on || null,
    }, "Opening created.", "We could not confirm the opening was created. Refresh openings to check before creating another.");
  };

  if (locked) return <p role="alert">You do not have access to service openings.</p>;

  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-8 sm:px-6">
      <PageHeader eyebrow="Operations" title="Service openings" action={(
        <button type="button" className="btn-secondary" onClick={load} disabled={busy || list.phase === "loading"}>
          Refresh openings
        </button>
      )} />
      {list.phase === "loading" && <p role="status">Loading service openings…</p>}
      {list.phase === "unavailable" && <p role="status">Service openings are unavailable.</p>}
      {list.phase === "error" && <p role="alert">Could not load service openings. Refresh to try again.</p>}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}

      {list.phase === "ready" && (
        <>
          {!form && (
            <button type="button" className="btn-primary" disabled={!canEdit} onClick={() => {
              setSelectedOpening(null);
              setForm(EMPTY_FORM);
              setClosing(null);
              setError("");
              setNotice("");
            }}>
              New opening
            </button>
          )}
          {form && (
            <Card hover={false}>
              <form className="grid gap-3" onSubmit={createOpening}>
                <h2 className="font-serif text-xl text-equine-ink">New opening</h2>
                <fieldset disabled={!canEdit} className="grid gap-3 sm:grid-cols-2">
                  <label className="grid gap-1">
                    Service
                    <select className={FIELD_CLASS} name="service" value={form.service} onChange={setField} required>
                      <option value="">Choose a service</option>
                      {services.map((service) => <option key={service} value={service}>{SERVICES[service]}</option>)}
                    </select>
                  </label>
                  <label className="grid gap-1">
                    Label (optional)
                    <input className={FIELD_CLASS} name="label" value={form.label} onChange={setField} maxLength={120} />
                  </label>
                  <label className="grid gap-1">
                    Capacity
                    <input className={FIELD_CLASS} name="capacity" type="number" min="1" max="500" step="1" value={form.capacity} onChange={setField} required />
                  </label>
                  <label className="grid gap-1">
                    Start date (optional)
                    <input className={FIELD_CLASS} name="starts_on" type="date" value={form.starts_on} onChange={setField} />
                  </label>
                </fieldset>
                <div className="flex flex-wrap gap-2">
                  <button type="submit" className="btn-primary" disabled={!canEdit}>Create opening</button>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setForm(null); setError(""); }}>Cancel</button>
                </div>
              </form>
            </Card>
          )}
          {!list.items.length ? <Empty>No service openings yet.</Empty> : (
            <ul className="grid gap-3">
              {list.items.map((opening) => (
                <li key={opening.id}>
                  <Card hover={false}>
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <h2 className="font-serif text-xl text-equine-ink">{opening.label}</h2>
                        <p className="text-sm text-equine-inkMuted">
                          {SERVICES[opening.service] || opening.service} · {opening.status === "closed" ? "Closed" : "Open"}
                          {" · Capacity "}{opening.capacity}
                        </p>
                        {opening.starts_on && <p className="text-sm text-equine-inkMuted">Starts {fmtDate(opening.starts_on)}</p>}
                        {opening.status === "open" && opening.places_free != null && <p className="text-sm text-equine-inkMuted">Places free: {opening.places_free}</p>}
                      </div>
                      {services.includes(opening.service) && !form && (
                        <div className="flex flex-wrap gap-2">
                          {["inquiries", "offers"].map(view => {
                            const offers = view === "offers";
                            const expanded = selectedOpening === opening.id && showOffers === offers;
                            const action = expanded ? "Hide" : "View";
                            return (
                              <button key={view} type="button" className="btn-secondary" disabled={!canEdit}
                                aria-expanded={expanded} aria-label={`${action} ${view} for ${opening.label}`}
                                onClick={() => {
                                  setClosing(null);
                                  setShowOffers(offers);
                                  setSelectedOpening(expanded ? null : opening.id);
                                }}>
                                {action} {view}
                              </button>
                            );
                          })}
                        </div>
                      )}
                      {opening.status === "open" && !form && (
                        closing === opening.id ? (
                          <div className="space-y-2">
                            <p>Close this opening?</p>
                            <div className="flex flex-wrap gap-2">
                              <button type="button" className="btn-primary" disabled={!canEdit} onClick={() => write(
                                ENDPOINT + "/" + encodeURIComponent(opening.id) + "/close",
                                undefined,
                                "Opening closed.",
                                "We could not confirm the opening was closed. Refresh openings to check its status.",
                              )}>Yes, close opening</button>
                              <button type="button" className="btn-secondary" disabled={busy} onClick={() => setClosing(null)}>Keep open</button>
                            </div>
                          </div>
                        ) : (
                          <button type="button" className="btn-secondary" disabled={!canEdit} onClick={() => { setSelectedOpening(null); setClosing(opening.id); }}>
                            Close opening
                          </button>
                        )
                      )}
                    </div>
                    {selectedOpening === opening.id && services.includes(opening.service) && (
                      showOffers
                        ? <ServiceOpeningOffers opening={opening} onWritingChange={setBusy} onAvailability={updateAvailability} />
                        : <ServiceOpeningInquiries opening={opening} onWritingChange={setBusy} />
                    )}
                  </Card>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
