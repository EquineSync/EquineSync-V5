import React, { useCallback, useEffect, useRef, useState } from "react";
import { ClipboardList } from "lucide-react";
import { toast } from "sonner";
import { api } from "../../lib/api";
import { Card, StatusPill } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { refusal } from "../../lib/providerVisits";
import { LOCATION_LABEL, PRICED, PRICE_TYPE_LABEL, priceLabel, unclear } from "../../lib/providerServiceMenu";

// FF-46-R002: the provider's own service menu (core/provider_service_menu.py). The provider sells and provides each
// service and reviews its requests; nothing here books a visit or charges anything. Every route is 404 while
// PROVIDER_FEATURES omits `service_menu`, so the card shows only after its own read has answered.
const ROUTE = "/service-provider/service-menu";
const VISITS = "/service-provider/visits";   // provider_visits' own read (routes/provider_visits.py)
const EMPTY = { name: "", description: "", location_type: "barn_visit", price_type: "fixed", price: "", agreement_link: "", terms: "" };
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";
const LABEL = "text-[12.5px] text-equine-inkMuted";

const formOf = (row) => ({
  name: row.name || "", description: row.description || "", location_type: row.location_type || "barn_visit",
  price_type: row.price_type || "fixed", price: typeof row.price_cents === "number" ? String(row.price_cents / 100) : "",
  agreement_link: row.agreement_link || "", terms: row.terms || "",
});

// The body the server's ServiceIn takes. A quote is sent without an amount: the server refuses one.
const bodyOf = (form) => ({
  name: form.name.trim(),
  description: form.description.trim() || null,
  location_type: form.location_type,
  price_type: form.price_type,
  price: PRICED.includes(form.price_type) ? (form.price === "" ? null : Number(form.price)) : null,
  agreement_link: form.agreement_link.trim() || null,
  terms: form.terms,
});

function ServiceForm({ form, setForm, busy, locations, priceTypes, testid, termsNote }) {
  const set = (key) => (event) => setForm((before) => ({ ...before, [key]: event.target.value }));
  return (
    <fieldset disabled={busy} className="grid gap-3 sm:grid-cols-2">
      <label className={`${LABEL} sm:col-span-2`}>Service name
        <input className={FIELD} maxLength={120} value={form.name} onChange={set("name")} data-testid={`${testid}-name`} />
      </label>
      <label className={`${LABEL} sm:col-span-2`}>What&apos;s included (optional)
        <textarea className={FIELD} rows={3} maxLength={2000} value={form.description} onChange={set("description")} data-testid={`${testid}-description`} />
      </label>
      <label className={LABEL}>Where
        <select className={FIELD} value={form.location_type} onChange={set("location_type")} data-testid={`${testid}-location`}>
          {locations.map((key) => <option key={key} value={key}>{LOCATION_LABEL[key] || key}</option>)}
        </select>
      </label>
      <label className={LABEL}>Price type
        <select className={FIELD} value={form.price_type} onChange={set("price_type")} data-testid={`${testid}-price-type`}>
          {priceTypes.map((key) => <option key={key} value={key}>{PRICE_TYPE_LABEL[key] || key}</option>)}
        </select>
      </label>
      {PRICED.includes(form.price_type) ? (
        <label className={LABEL}>Amount in dollars
          <input className={FIELD} type="number" min="0.01" max="1000000" step="0.01" inputMode="decimal" value={form.price} onChange={set("price")} data-testid={`${testid}-price`} />
        </label>
      ) : (
        <p className={`${LABEL} self-end`}>A quote has no price until you quote it.</p>
      )}
      <label className={LABEL}>Agreement link (optional)
        <input className={FIELD} type="url" maxLength={500} placeholder="https://" value={form.agreement_link} onChange={set("agreement_link")} data-testid={`${testid}-agreement`} />
      </label>
      <label className={`${LABEL} sm:col-span-2`}>Terms
        <textarea className={FIELD} rows={4} maxLength={10000} value={form.terms} onChange={set("terms")} data-testid={`${testid}-terms`} />
      </label>
      {termsNote && <p className={`${LABEL} sm:col-span-2`}>{termsNote}</p>}
    </fieldset>
  );
}

export default function ProviderServiceMenuCard() {
  const [items, setItems] = useState(null);
  const [locations, setLocations] = useState(Object.keys(LOCATION_LABEL));
  const [priceTypes, setPriceTypes] = useState(Object.keys(PRICE_TYPE_LABEL));
  const [failed, setFailed] = useState(false);
  const [visitsOn, setVisitsOn] = useState(false);   // provider_visits answers: owners can reach this menu
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [editing, setEditing] = useState(null);   // { id, revision, terms_version, form }
  const [retiring, setRetiring] = useState(null);
  const [busy, setBusy] = useState(null);         // "add", or the id of the service being saved or retired
  const [notice, setNotice] = useState(null);     // { id, text }: id "add" for the add form, else the service's id
  const gate = useRef(false);   // one write at a time: a double click sends once
  const loaded = useRef(false);
  const { capture, requestConfig } = useOperationalContext(() => {
    setItems(null); setAdding(false); setEditing(null); setRetiring(null); setNotice(null); setBusy(null); setVisitsOn(false);
    gate.current = false; loaded.current = false;
  });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(ROUTE, requestConfig);
      if (!current()) return;
      loaded.current = true;
      setItems(Array.isArray(data?.items) ? data.items : []);
      if (Array.isArray(data?.location_types) && data.location_types.length) setLocations(data.location_types);
      if (Array.isArray(data?.price_types) && data.price_types.length) setPriceTypes(data.price_types);
      setFailed(false);
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { loaded.current = false; setItems(null); return; }   // off, or not a provider
      if (loaded.current) setFailed(true);   // a failed first load says nothing about the switch, so the card stays away
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  // An owner asks from a horse with one of this provider's visits, which only provider_visits shows (its own switch):
  // the sentence saying so shows only where the provider's own visits read answers. Asked only once the menu has
  // answered, so with service_menu off the dashboard makes no read it didn't make before.
  const loadVisits = useCallback(async () => {
    const current = capture();
    try {
      await api.get(VISITS, requestConfig);
      if (current()) setVisitsOn(true);
    } catch {
      // off, refused or no answer: the sentence stays away
    }
  }, [capture, requestConfig]);
  const shown = items !== null;
  useEffect(() => { if (shown) loadVisits(); }, [shown, loadVisits]);

  // One write path: the gate, the late-answer check, the server's words, and an unclear write never sent again.
  const write = async (key, send, { done, unclearText, onDone, onStale }) => {
    if (gate.current) return;
    gate.current = true;
    const current = capture();
    setBusy(key); setNotice(null);
    try {
      await send();
      if (!current()) return;
      onDone?.();
      toast.success(done);
      await load();
    } catch (error) {
      if (!current()) return;
      if (unclear(error)) {
        setNotice({ id: key, text: unclearText });
        await load();
      } else {
        setNotice({ id: key, text: refusal(error, "That could not be saved. Check the details and try again.") });
        if ([404, 409].includes(error?.response?.status)) { onStale?.(); await load(); }   // it changed: show what is true now
      }
    } finally {
      gate.current = false;
      if (current()) setBusy(null);
    }
  };

  const add = (event) => {
    event.preventDefault();
    write("add", () => api.post(ROUTE, bodyOf(form), requestConfig), {
      done: "Added to your menu.",
      unclearText: "We couldn't confirm the service was added. Check your menu below before adding it again.",
      onDone: () => { setForm(EMPTY); setAdding(false); },
    });
  };

  const save = (event) => {
    event.preventDefault();
    const { id, revision, form: edited } = editing;
    write(id, () => api.put(`${ROUTE}/${encodeURIComponent(id)}`, { ...bodyOf(edited), revision }, requestConfig), {
      done: "Service saved.",
      unclearText: "We couldn't confirm the change was saved. Check the service below before trying again.",
      onDone: () => setEditing(null),
      onStale: () => setEditing(null),   // a stale revision is never saved over: open it again from what is true now
    });
  };

  const retire = (id) => write(id, () => api.post(`${ROUTE}/${encodeURIComponent(id)}/retire`, {}, requestConfig), {
    done: "Service retired. It's no longer on your menu.",
    unclearText: "We couldn't confirm the service was retired. Check your menu below before trying again.",
    onDone: () => setRetiring(null),
  });

  if (items === null) return null;
  const working = busy !== null;
  return (
    <Card hover={false} className="mb-10" data-testid="provider-service-menu">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-2">
        <div className="flex items-center gap-2">
          <ClipboardList className="w-4 h-4 text-equine-lilac" />
          <h2 className="font-display text-2xl text-equine-ink">Your service menu</h2>
        </div>
        {!adding && (
          <button type="button" className="btn-secondary text-[12px]" disabled={working} onClick={() => { setAdding(true); setNotice(null); }} data-testid="provider-service-add-open">
            Add a service
          </button>
        )}
      </div>
      <p className="text-sm text-equine-inkMuted mb-5">
        {visitsOn && (
          <span data-testid="provider-service-menu-who-asks">
            The adult owner or co-owner of a horse with one of your visits can ask for a service on your menu, or make a custom request, from that horse&apos;s page.{" "}
          </span>
        )}
        You sell and provide each service, and you review every request. A request doesn&apos;t book a visit or charge anything.
      </p>
      {failed && (
        <p className="text-sm text-equine-clay mb-4" data-testid="provider-service-menu-failed">
          Your menu could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button>
        </p>
      )}

      {adding && (
        <form onSubmit={add} className="border border-equine-graphite/30 rounded-lg p-4 mb-6" data-testid="provider-service-add-form">
          <h3 className="text-sm text-equine-ink mb-3">New service</h3>
          <ServiceForm form={form} setForm={setForm} busy={busy === "add"} locations={locations} priceTypes={priceTypes} testid="provider-service-add" />
          {notice?.id === "add" && <p className="text-sm text-equine-clay mt-3" role="status" data-testid="provider-service-add-notice">{notice.text}</p>}
          <div className="flex gap-3 items-center mt-3">
            <button type="submit" className="btn-primary" disabled={working || !form.name.trim() || !form.terms.trim()} data-testid="provider-service-add-send">
              {busy === "add" ? "Adding..." : "Add to my menu"}
            </button>
            <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy === "add"} onClick={() => { setAdding(false); setNotice(null); }}>Cancel</button>
          </div>
        </form>
      )}

      {items.length === 0 && !failed && (
        <p className="text-sm text-equine-inkMuted" data-testid="provider-service-menu-empty">No services on your menu yet.</p>
      )}
      <ul className="space-y-3">
        {items.map((row) => {
          const isEditing = editing?.id === row.id;
          return (
            <li key={row.id} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`provider-service-${row.id}`}>
              <div className="flex items-center justify-between gap-3 flex-wrap">
                <div className="text-sm text-equine-ink break-words min-w-0">{row.name}</div>
                <StatusPill tone={row.active ? "success" : "neutral"}>{row.active ? "On your menu" : "Retired"}</StatusPill>
              </div>
              <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
                {[LOCATION_LABEL[row.location_type] || row.location_type, priceLabel(row), row.terms_version ? `Terms version ${row.terms_version}` : null].filter(Boolean).join(" · ")}
              </div>
              {row.description && <p className="text-[12.5px] text-equine-ink mt-1 whitespace-pre-wrap break-words">{row.description}</p>}
              {row.agreement_link && (
                <a href={row.agreement_link} target="_blank" rel="noopener noreferrer" className="text-[12.5px] underline text-equine-inkMuted mt-1 inline-block break-all">Agreement</a>
              )}
              {!isEditing && retiring !== row.id && row.active && (
                <div className="flex gap-3 mt-2">
                  <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={working}
                    onClick={() => { setEditing({ id: row.id, revision: row.revision, terms_version: row.terms_version, form: formOf(row) }); setRetiring(null); setNotice(null); }}
                    data-testid={`provider-service-edit-${row.id}`}>Edit</button>
                  <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={working}
                    onClick={() => { setRetiring(row.id); setEditing(null); setNotice(null); }} data-testid={`provider-service-retire-${row.id}`}>Retire</button>
                </div>
              )}
              {retiring === row.id && row.active && (
                <div className="mt-2 space-y-2" data-testid={`provider-service-retire-confirm-${row.id}`}>
                  <p className="text-[12.5px] text-equine-ink">Retire this service? It leaves your menu for good; requests that named it keep it as it was offered.</p>
                  <div className="flex gap-3">
                    <button type="button" className="btn-secondary text-[12px]" disabled={working} onClick={() => retire(row.id)} data-testid={`provider-service-retire-yes-${row.id}`}>
                      {busy === row.id ? "Retiring..." : "Yes, retire it"}
                    </button>
                    <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy === row.id} onClick={() => setRetiring(null)}>Keep it</button>
                  </div>
                </div>
              )}
              {isEditing && (
                <form onSubmit={save} className="mt-3" data-testid={`provider-service-edit-form-${row.id}`}>
                  <ServiceForm form={editing.form} busy={busy === row.id} locations={locations} priceTypes={priceTypes} testid={`provider-service-edit-${row.id}`}
                    setForm={(update) => setEditing((before) => ({ ...before, form: typeof update === "function" ? update(before.form) : update }))}
                    termsNote={`Changing the terms adds terms version ${(editing.terms_version || 0) + 1}. Requests already sent keep the version they were sent with.`} />
                  <div className="flex gap-3 items-center mt-3">
                    <button type="submit" className="btn-primary" disabled={working || !editing.form.name.trim() || !editing.form.terms.trim()} data-testid={`provider-service-save-${row.id}`}>
                      {busy === row.id ? "Saving..." : "Save"}
                    </button>
                    <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy === row.id} onClick={() => { setEditing(null); setNotice(null); }}>Cancel</button>
                  </div>
                </form>
              )}
              {notice?.id === row.id && <p className="text-sm text-equine-clay mt-2" role="status" data-testid={`provider-service-notice-${row.id}`}>{notice.text}</p>}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
