import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { newOperationId, refusal } from "../lib/providerVisits";
import { CLIENT_STATUS, LOCATION_LABEL, WAITING, priceLabel, requestTitle, unclear } from "../lib/providerServiceMenu";

// FF-46-R002: on the owner horse page, beside the horse's provider visits, the owner side opens a provider's service
// menu, asks for one of its services or makes a custom request (always available), and follows its own requests for
// this horse. The providers offered are those on the horse's visits (`providers`, from the visits read; an id is
// never shown) and those holding a current grant on it, with a visit or not (the eligibility read's `providers`). Where
// that grant doesn't show them who owns the horse, or the provider is there only through a visit, the form says the
// request won't show the owner's name: the provider is told who asked only while such a grant shows the owner. A horse's adult owner or co-owner may send one, or a minor owner's verified guardian: "Request a
// Service" shows only where the eligibility read, which runs the request route's own checks, says so for this horse,
// and there is a provider to ask. A lessee, staff member or minor owner sees no form. A person's own requests list,
// with Withdraw, whether or not there is a provider to ask. A request never books or charges anything. Every route is 404 while
// PROVIDER_FEATURES omits `service_menu`, so nothing shows until the requester's own list has answered.
const MINE = "/me/provider-service-requests";
const ELIGIBILITY = `${MINE}/eligibility`;
const menuRoute = (providerId) => `/provider-menus/${encodeURIComponent(providerId)}`;
const EMPTY_FORM = { details: "", custom_title: "" };
const CUSTOM = "custom";
export const NAME_HIDDEN = "This provider can't see who owns this horse, so your request won't show your name.";
// The eligibility read's providers: each with a string id, kept as the server sent them; anything else is dropped.
const grantedFrom = (data) => (Array.isArray(data?.providers)
  ? data.providers.filter((p) => p && typeof p === "object" && typeof p.id === "string" && p.id) : []);

export default function OwnerProviderServices({ horseId, providers = [] }) {
  const [requests, setRequests] = useState(null);   // null: not shown (off, refused, or not answered yet)
  const [eligible, setEligible] = useState(false);  // the request route's checks admit this person for this horse
  const [granted, setGranted] = useState([]);       // the providers with a current grant on it, from the same read
  // Whether that read carried a providers list at all: an older server sends none, and names everyone who asks, so the
  // form says nothing about names then.
  const [told, setTold] = useState(false);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(null);           // the provider whose menu is open
  const [menu, setMenu] = useState(null);           // the open provider's menu: { data } or { error }
  const [choice, setChoice] = useState(null);       // a service id, or CUSTOM
  const [form, setForm] = useState(EMPTY_FORM);
  const [sending, setSending] = useState(false);
  const [formNotice, setFormNotice] = useState(null);
  const [withdrawing, setWithdrawing] = useState(null);
  const [rowNotice, setRowNotice] = useState(null);  // { id, text }
  const gate = useRef(false);       // one write at a time: a double click sends once
  const pending = useRef({});       // request key -> the operation id of a request not yet answered, kept for a retry
  // Each write takes a number. Hiding the section frees the gate while a send can still be out (refused with 404, it
  // reads the list and then the menu), so a later write can start before that send has ended. A send that ends frees
  // the gate, and ends "Sending...", only if no write has started since.
  const writeNo = useRef(0);
  // Reads can answer out of order, so each read of a menu, and of the list of requests, takes a number, and only the
  // latest one's answer or failure is used. Close services and a reset make a menu read still out unused too.
  const menuRead = useRef(0);
  const listRead = useRef(0);
  const horse = useRef(horseId); horse.current = horseId;
  const loaded = useRef(false);
  // Hides the section and forgets what was on screen. The operation ids stay: a send can be out, or its answer lost,
  // when the list is refused, and a person who saw the notice for a lost answer was told that sending it again
  // unchanged won't make a second request.
  // (The server looks an id up for the person who sent it. After a change of person, role or barn this section stays
  // hidden, so it sends no request for a service, until the page builds it again.)
  const reset = useCallback(() => {
    menuRead.current += 1; listRead.current += 1;
    setRequests(null); setEligible(false); setOpen(null); setMenu(null); setChoice(null); setForm(EMPTY_FORM); setSending(false);
    setFormNotice(null); setWithdrawing(null); setRowNotice(null);
    gate.current = false; loaded.current = false;
  }, []);
  const { capture: captureScope, requestConfig } = useOperationalContext(reset);
  // An answer counts only for the person, role, barn and horse it was asked for.
  const capture = useCallback(() => {
    const current = captureScope(), asked = horse.current;
    return () => current() && horse.current === asked;
  }, [captureScope]);

  const loadRequests = useCallback(async () => {
    const current = capture();
    // "Try again" reads the list whenever it is pressed, so its read can be out while a send or a withdrawal is saved
    // and reads the list itself, or while a second Try again does. The earlier read may have been served first.
    const read = listRead.current + 1;
    listRead.current = read;
    const latest = () => current() && listRead.current === read;
    try {
      const { data } = await api.get(MINE, requestConfig);
      if (!latest()) return;
      loaded.current = true;
      setRequests(Array.isArray(data?.items) ? data.items : []); setFailed(false);
    } catch (error) {
      if (!latest()) return;
      if ([403, 404].includes(error?.response?.status)) { loaded.current = false; reset(); return; }   // switched off
      if (loaded.current) setFailed(true);   // a failed first load says nothing about the switch, so nothing shows
    }
  }, [capture, requestConfig, reset]);
  useEffect(() => { loadRequests(); }, [loadRequests]);

  // Only an answer of may_request: true offers the form; a refusal (403, 404), no answer, or an answer without the
  // field is a no. The read is per horse, so a new horse starts from no. It is sent once the list of requests has
  // answered: with service_menu off that list's 404 is the one read that says so, and nothing more is asked.
  const loadEligibility = useCallback(async () => {
    const current = capture();
    setEligible(false);
    setGranted([]);
    setTold(false);
    try {
      const { data } = await api.get(ELIGIBILITY, { ...requestConfig, params: { horse_id: horseId } });
      if (current()) {
        setEligible(data?.may_request === true);
        setGranted(grantedFrom(data));
        setTold(Array.isArray(data?.providers));
      }
    } catch {
      // a refusal or no answer: the form stays hidden
    }
  }, [capture, requestConfig, horseId]);
  const listed = requests !== null;
  useEffect(() => { if (listed) loadEligibility(); }, [listed, loadEligibility]);

  // Opening a provider clears the menu held and reads that provider's, and a menu is drawn only while a provider is
  // open (shown, below). So a menu that is drawn is always the open provider's: a provider closed and opened again, or
  // opened after another, shows its own latest read.
  const loadMenu = useCallback(async (providerId) => {
    const current = capture();
    const read = menuRead.current + 1;
    menuRead.current = read;
    const latest = () => current() && menuRead.current === read;
    try {
      const { data } = await api.get(menuRoute(providerId), requestConfig);
      if (latest()) setMenu({ data });
    } catch (error) {
      if (latest()) setMenu({ error: refusal(error, "This provider's services could not be loaded. Try again.") });
    }
  }, [capture, requestConfig]);

  const toggle = (providerId) => {
    if (sending) return;
    setChoice(null); setForm(EMPTY_FORM); setFormNotice(null);
    setMenu(null);
    if (open === providerId) { menuRead.current += 1; setOpen(null); return; }   // Close services
    setOpen(providerId);
    loadMenu(providerId);
  };

  const choose = (value) => {
    if (sending) return;
    setChoice(value); setForm(EMPTY_FORM); setFormNotice(null);
  };

  const send = async (event) => {
    event.preventDefault();
    if (gate.current || !open || !choice) return;
    gate.current = true;
    const current = capture();
    const write = writeNo.current + 1;
    writeNo.current = write;
    const providerId = open;
    const body = choice === CUSTOM
      ? { horse_id: horseId, custom_title: form.custom_title.trim(), details: form.details.trim() || null }
      : { horse_id: horseId, service_id: choice, details: form.details.trim() || null };
    // One id per intended request until the server answers it: sending the same request again after a lost answer
    // returns the one already made instead of a second (core.provider_service_menu._replay).
    const key = JSON.stringify([providerId, body]);
    pending.current[key] = pending.current[key] || newOperationId();
    const answered = () => { delete pending.current[key]; };
    setSending(true); setFormNotice(null);
    try {
      const { data } = await api.post(`${menuRoute(providerId)}/requests`, { ...body, operation_id: pending.current[key] }, requestConfig);
      if (!current()) return;
      answered();
      if (data?.status && data.status !== WAITING) {
        // The server returned the request this id already made (core.provider_service_menu._replay) and it is no longer
        // waiting: it was answered, or it ended, since. Nothing new was made; the id is dropped, so sending again makes one.
        const label = (CLIENT_STATUS[data.status]?.[1] || String(data.status)).toLowerCase();
        if (data.status === "accepted") {
          // Nothing more to send: the form closes, as after a send, so the same work isn't asked for twice.
          setChoice(null); setForm(EMPTY_FORM);
          setFormNotice("That request was already sent, and it is now accepted. See it below.");
        } else {
          setFormNotice(`That request was already sent, and it is ${data.status === "withdrawn" ? label : `now ${label}`}. Send it again to make a new request.`);
        }
        await loadRequests();
        return;
      }
      setChoice(null); setForm(EMPTY_FORM);
      toast.success("Request sent. It doesn't book a visit or charge anything.");
      await loadRequests();
    } catch (error) {
      if (!current()) return;
      if (unclear(error)) {
        setFormNotice("We couldn't confirm your request was sent. Check your requests below. Sending it again unchanged won't make a second request.");
        await loadRequests();
      } else {
        answered();
        setFormNotice(refusal(error, "Your request could not be sent. Check the details and try again."));
        if (error?.response?.status === 404) await loadRequests();   // switched off meanwhile: its 404 hides the section
        // The menu changed. Not when that list read said the menus are off: nothing more is asked then. (If a later
        // list read was already out, this one's answer is not used, so the menu is read once more before that one hides it.)
        if (error?.response?.status === 404 && choice !== CUSTOM && loaded.current) await loadMenu(providerId);
        if (error?.response?.status === 409) await loadRequests();
      }
    } finally {
      if (writeNo.current === write) {   // not when a later write has started: the gate is that write's to free
        gate.current = false;
        if (current()) setSending(false);
      }
    }
  };

  const withdraw = async (row) => {
    if (gate.current) return;
    gate.current = true;
    writeNo.current += 1;   // an earlier send still finishing leaves the gate to this withdrawal
    const current = capture();
    setWithdrawing(row.id); setRowNotice(null);
    try {
      await api.post(`${MINE}/${encodeURIComponent(row.id)}/withdraw`, {}, requestConfig);
      if (!current()) return;
      toast.success("Request withdrawn.");
      await loadRequests();
    } catch (error) {
      if (!current()) return;
      setRowNotice({ id: row.id, text: unclear(error)
        ? "We couldn't confirm the withdrawal. Check this request's status before trying again."
        : refusal(error, "The request could not be withdrawn. Try again.") });
      await loadRequests();   // show what is true now
    } finally {
      gate.current = false;
      if (current()) setWithdrawing(null);
    }
  };

  if (requests === null) return null;
  const mine = requests.filter((row) => row.horse_id === horseId);
  // A provider on a visit keeps the visit's name; one with a grant only takes the eligibility read's.
  const offered = [...providers, ...granted.filter((p) => !providers.some((v) => v.id === p.id))];
  const nameShown = (id) => granted.some((p) => p.id === id && p.shows_name === true);
  const asking = eligible && offered.length > 0;
  // A refused withdrawal of a request the list read after it no longer shows (a guardian's that is no longer theirs):
  // its words stay, below the list, so the request doesn't go without a word.
  const gone = rowNotice && !mine.some((row) => row.id === rowNotice.id) ? rowNotice : null;
  if (!asking && mine.length === 0 && !failed && !gone) return null;
  const busy = sending || withdrawing !== null;
  // Only while a provider is open: a refused send can read a menu after the section was hidden and listed again.
  const shown = open ? menu : null;
  const providerName = shown?.data?.provider?.name || offered.find((p) => p.id === open)?.name || "This provider";
  const services = shown?.data?.services || [];
  const chosen = services.find((service) => service.id === choice);
  const ready = choice === CUSTOM ? form.custom_title.trim() && form.details.trim() : Boolean(chosen);

  return (
    <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4" data-testid="owner-provider-services">
      {asking && (
        <>
        <div className="label-eyebrow mb-2" data-testid="owner-provider-services-ask">Request a Service</div>
        <p className="text-sm text-equine-inkMuted">
          Ask a provider who has this horse shared with them, or a visit for it, for a service on their menu, or describe what you need. A request doesn&apos;t book a visit or charge anything: the provider accepts or declines it, and gives a reason for a decline. The horse&apos;s adult owner or co-owner can send one, and so can a minor owner&apos;s guardian.
        </p>
        {offered.length > 0 && (
          <div className="flex gap-2 flex-wrap mt-2">
            {offered.map((provider) => (
              <button key={provider.id} type="button" className="btn-secondary" disabled={sending} aria-expanded={open === provider.id}
                onClick={() => toggle(provider.id)} data-testid={`owner-provider-services-open-${provider.id}`}>
                {open === provider.id ? "Close services" : `Services from ${provider.name || "this provider"}`}
              </button>
            ))}
          </div>
        )}

        {open && !shown && <p className="mt-2 text-sm text-equine-inkMuted" role="status">Loading services...</p>}
        {shown?.error && (
          <p className="mt-2 text-sm text-equine-clay break-words" role="status" data-testid="owner-provider-menu-error">
            {shown.error} <button type="button" className="underline" onClick={() => { setMenu(null); loadMenu(open); }}>Try again</button>
          </p>
        )}
        {shown?.data && (
          <div className="mt-3 space-y-3" data-testid="owner-provider-menu">
            <p className="text-sm text-equine-ivory break-words">
              Sold and provided by {providerName}, who reviews each request.
            </p>
            {services.length === 0 && (
              <p className="text-sm text-equine-inkMuted" data-testid="owner-provider-menu-empty">No services on this provider&apos;s menu right now. You can still make a custom request.</p>
            )}
            <ul className="space-y-3">
              {services.map((service) => (
                <li key={service.id} className="rounded border border-equine-silver/10 p-3" data-testid={`owner-provider-service-${service.id}`}>
                  <div className="text-equine-ivory break-words">{service.name}</div>
                  <div className="text-sm text-equine-inkMuted break-words">
                    {[LOCATION_LABEL[service.location_type] || service.location_type, priceLabel(service)].filter(Boolean).join(" · ")}
                  </div>
                  {service.description && <p className="text-sm text-equine-ivory mt-1 whitespace-pre-wrap break-words">{service.description}</p>}
                  {service.terms && (
                    <div className="mt-1 text-sm text-equine-inkMuted">
                      <div>Terms{service.terms_version ? ` (version ${service.terms_version})` : ""}</div>
                      <p className="whitespace-pre-wrap break-words text-equine-ivory">{service.terms}</p>
                    </div>
                  )}
                  {service.agreement_link && (
                    <a href={service.agreement_link} target="_blank" rel="noopener noreferrer" className="mt-1 inline-block text-sm underline text-equine-inkMuted break-all">Open the agreement</a>
                  )}
                  {choice !== service.id && (
                    <div><button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => choose(service.id)} data-testid={`owner-provider-service-ask-${service.id}`}>Ask for this service</button></div>
                  )}
                </li>
              ))}
            </ul>
            {choice !== CUSTOM && (
              <div>
                {shown.data.custom_request?.note && <p className="text-sm text-equine-inkMuted">{shown.data.custom_request.note}</p>}
                <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => choose(CUSTOM)} data-testid="owner-provider-custom-open">Make a custom request</button>
              </div>
            )}
            {choice && (choice === CUSTOM || chosen) && (
              <form onSubmit={send} className="space-y-2 rounded border border-equine-silver/10 p-3" data-testid="owner-provider-request-form">
                <div className="text-sm text-equine-ivory break-words">
                  {choice === CUSTOM ? `A custom request to ${providerName}` : `Ask ${providerName} for ${chosen.name}`}
                </div>
                {told && !nameShown(open) && (
                  <p className="text-sm text-equine-inkMuted" data-testid="owner-provider-request-name-hidden">{NAME_HIDDEN}</p>
                )}
                <fieldset disabled={sending} className="space-y-2">
                  {choice === CUSTOM && (
                    <label className="block text-sm text-equine-inkMuted">What you need
                      <input className="input-luxe w-full" maxLength={200} value={form.custom_title}
                        onChange={(event) => setForm((before) => ({ ...before, custom_title: event.target.value }))} data-testid="owner-provider-request-title" />
                    </label>
                  )}
                  <label className="block text-sm text-equine-inkMuted">{choice === CUSTOM ? "Details" : "Details (optional)"}
                    <textarea className="input-luxe w-full" rows={3} maxLength={4000} value={form.details}
                      onChange={(event) => setForm((before) => ({ ...before, details: event.target.value }))} data-testid="owner-provider-request-details" />
                  </label>
                </fieldset>
                <div className="flex gap-2 flex-wrap">
                  <button type="submit" className="btn-secondary" disabled={busy || !ready} data-testid="owner-provider-request-send">{sending ? "Sending..." : "Send request"}</button>
                  <button type="button" className="btn-secondary" disabled={sending} onClick={() => choose(null)}>Cancel</button>
                </div>
              </form>
            )}
            {/* Outside the form: a refusal stays on screen when the service it was about has left the menu. */}
            {formNotice && <p className="text-sm text-equine-clay break-words" role="status" data-testid="owner-provider-request-notice">{formNotice}</p>}
          </div>
        )}
        </>
      )}

      {(mine.length > 0 || failed) && (
        <div className={asking ? "mt-4" : ""} data-testid="owner-provider-requests">
          <div className="label-eyebrow mb-2">My Service Requests</div>
          {failed && (
            <p className="mb-2 text-sm text-equine-clay" data-testid="owner-provider-requests-stale">
              This may be out of date. <button type="button" className="underline" onClick={() => loadRequests()}>Try again</button>
            </p>
          )}
          <ul className="space-y-3">
            {mine.map((row) => {
              const [tone, label] = CLIENT_STATUS[row.status] || ["neutral", row.status];
              return (
                <li key={row.id} className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`owner-provider-request-${row.id}`}>
                  <div className="flex items-start justify-between gap-3 flex-wrap">
                    <div className="min-w-0">
                      <div className="text-equine-ivory break-words">{requestTitle(row)}{!row.service && " (custom request)"}</div>
                      <div className="text-sm text-equine-inkMuted break-words">
                        {[row.provider_name, row.created_at ? `Sent ${fmtDate(row.created_at)}` : null,
                          row.service ? priceLabel(row.service) : null,
                          row.service?.terms_version ? `terms version ${row.service.terms_version}` : null].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <StatusPill tone={tone}>{label}</StatusPill>
                  </div>
                  {row.details && <p className="mt-1 text-sm text-equine-ivory whitespace-pre-wrap break-words">{row.details}</p>}
                  {row.decision?.note && <p className="mt-1 text-sm text-equine-ivory break-words">Provider&apos;s note: {row.decision.note}</p>}
                  {rowNotice?.id === row.id && <p className="mt-1 text-sm text-equine-clay break-words" role="status" data-testid="owner-provider-request-row-notice">{rowNotice.text}</p>}
                  {row.status === WAITING && (
                    <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => withdraw(row)} data-testid={`owner-provider-request-withdraw-${row.id}`}>
                      {withdrawing === row.id ? "Withdrawing..." : "Withdraw"}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {gone && (
        <p className={`${asking || mine.length > 0 || failed ? "mt-4 " : ""}text-sm text-equine-clay break-words`} role="status" data-testid="owner-provider-request-gone-notice">
          {gone.text} That request is no longer listed here.
        </p>
      )}
    </section>
  );
}
