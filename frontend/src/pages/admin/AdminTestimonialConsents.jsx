/**
 * AdminTestimonialConsents — testimonial consent records (FF-45-R005; founder, 27 Oct 2026).
 *
 * Server: routes/testimonial_consents.py and core/testimonial_consents.py. Every route is 404 while
 * PROVIDER_FEATURES omits `testimonial_consents`, and only super_admin and platform_admin are admitted
 * (STAFF_ROLES), on a privileged session. Staff record a request for one person; the person signs it, or declines,
 * on their own Settings page, and for a minor a guardian must also authorize it. EquineSync publishes nothing: this
 * is the record to check before any use.
 *
 * Reached from Reports (TestimonialConsentsEntry below), which shows the entry only once the list answers. The
 * section map the sidebar uses (ADMIN_SECTION_CAPS) mirrors the server's SECTION_CAPABILITIES, which has no entry
 * for this switched feature.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../../context/AuthContext";
import { activeBarn, api, fmtDate, fmtDateTime } from "../../lib/api";
import { getPlatformRole } from "../../lib/permissions";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { adminReadError } from "../../lib/adminErrorText";
import { localInvoiceDate as localDay } from "../../lib/invoiceLocalDate";
import { CHANNEL_LABEL, MEDIUM_LABEL, STATUS_LABEL, detailOf, incentiveWords, named, unclearAnswer } from "../../lib/testimonialConsents";

export const ROUTE = "/admin/testimonial-consents";
export const PAGE = "/admin/portal/testimonial-consents";
export const STAFF_ROLES = ["super_admin", "platform_admin"];   // core/testimonial_consents.py STAFF_ROLES
const FILTERS = [["", "All"], ...Object.entries(STATUS_LABEL)];
const MEDIA = Object.keys(MEDIUM_LABEL);
const CHANNELS = Object.keys(CHANNEL_LABEL);
const BY = { subject: "the person", guardian: "a guardian", staff: "staff, recording a revocation given elsewhere" };
const FIELD = "w-full rounded-lg border border-equinesync-graphite/20 bg-equine-surface px-3 py-2 text-[14px] text-equinesync-graphite";
const LABEL = "block text-[14px] text-equinesync-graphite/75";
const BUTTON = "px-4 py-2 rounded-lg text-[14px] bg-equinesync-action text-equinesync-onAction disabled:opacity-50";
const QUIET = "px-3 py-1.5 rounded-lg text-[14px] border border-equinesync-graphite/20 bg-equine-surface text-equinesync-graphite disabled:opacity-50";
const NOTE = "text-[14px] text-equinesync-graphite/80";
const UNCLEAR = "We couldn't confirm whether that was saved. It has been reloaded: check its state before trying again.";
const NO_ACCESS = "You don't have access.";

const identityKey = (user) =>
  JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id, user?.role, user?.platform_role]);
// A plain 403 is a role refusal. One that names a privileged-session state is the admin shell's to explain.
const refusedRole = (error) => error?.response?.status === 403 && !privilegedSessionCode(error);

const StatusLabel = ({ status, testid }) => (
  <span data-testid={testid}
    className="inline-block rounded-full border border-equinesync-graphite/25 px-2 py-0.5 text-[14px] text-equinesync-graphite">
    {STATUS_LABEL[status] || status}
  </span>
);

const Fact = ({ label, children }) => (
  <div>
    <div className="text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/75">{label}</div>
    <div className="text-[14px] text-equinesync-graphite break-words">{children || "—"}</div>
  </div>
);

// The entry on Reports: only the roles the routes admit ask, and only a good answer shows it.
export function TestimonialConsentsEntry() {
  const { user } = useAuth() || {};
  return STAFF_ROLES.includes(getPlatformRole(user)) ? <Entry key={identityKey(user)} /> : null;
}

function Entry() {
  const [answer, setAnswer] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => setAnswer(null));
  useEffect(() => {
    const current = capture();
    Promise.resolve()
      .then(() => api.get(ROUTE, { ...requestConfig, params: { status: "requested" } }))
      .then((response) => {
        const items = response?.data?.items;
        if (current() && Array.isArray(items)) setAnswer({ waiting: items.length });
      })
      // Any failure shows nothing: only the two roles the routes admit render this, so a role refusal can't arrive,
      // and a privileged-session refusal is the admin shell's.
      .catch(() => {});
  }, [capture, requestConfig]);
  if (!answer) return null;
  return (
    <div className="mt-8 rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-6" data-testid="admin-testimonial-consents-entry">
      <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/75 font-medium">Testimonial consents</div>
      <p className="mt-2 text-[14px] text-equinesync-graphite/80 max-w-2xl">
        Each person's written permission before their testimonial is used, and its withdrawal or revocation.{" "}
        <span data-testid="admin-testimonial-consents-waiting">
          {answer.waiting >= 500 ? "500 or more" : answer.waiting} waiting for a signature.
        </span>
      </p>
      <Link to={PAGE} className="mt-3 inline-block text-[14px] text-equinesync-graphite underline" data-testid="admin-testimonial-consents-open">
        Open testimonial consents
      </Link>
    </div>
  );
}

export default function AdminTestimonialConsents() {
  const { user } = useAuth() || {};
  return <ConsentsPage key={identityKey(user)} />;
}

function ConsentsPage() {
  const [status, setStatus] = useState("");
  const [items, setItems] = useState(null);
  const [view, setView] = useState("loading");   // loading | ready | off | refused | failed
  const [err, setErr] = useState(null);
  const [refusal, setRefusal] = useState(NO_ACCESS);
  const [open, setOpen] = useState(null);
  const [creating, setCreating] = useState(false);
  const latest = useRef(0);
  const listed = useRef(false);   // has a read succeeded since the page (or the session) began
  const shownFor = useRef(null);   // the filter the rows shown were read for
  const { capture, requestConfig } = useOperationalContext(() => {
    latest.current += 1; listed.current = false; setItems(null); setOpen(null); setCreating(false); setErr(null); setView("loading");
  });

  const load = useCallback(async () => {
    const ticket = ++latest.current;   // only the newest read fills the list: a slow one must not show under another filter
    const current = capture();
    setErr(null);
    try {
      const { data } = await api.get(ROUTE, { ...requestConfig, params: status ? { status } : {} });
      if (!current() || ticket !== latest.current) return;
      listed.current = true; shownFor.current = status; setItems(Array.isArray(data?.items) ? data.items : []); setView("ready");
    } catch (error) {
      if (!current() || ticket !== latest.current) return;
      if (error?.response?.status === 404) { setItems(null); setView("off"); }
      else if (refusedRole(error)) { setItems(null); setRefusal(detailOf(error, NO_ACCESS)); setView("refused"); }
      else if (!privilegedSessionCode(error)) {
        // A first read that fails says only that; the page's own words wait for a good answer (the switch may be off).
        // Rows kept under the same filter may be out of date (a status, or a row added or gone); another filter's
        // rows are cleared below.
        setErr(detailOf(error, !listed.current ? "This page could not be loaded."
          : shownFor.current === status ? "The list could not be refreshed and may be out of date."
            : "The consents could not be loaded."));
        if (!listed.current) setView("failed");
        else if (shownFor.current !== status) { shownFor.current = null; setItems(null); }   // another filter's rows: not shown under this one
      }
    }
  }, [capture, requestConfig, status]);
  useEffect(() => { load(); }, [load]);
  const newest = useRef(load);   // a write that lands after a filter change reloads the current filter
  newest.current = load;
  const shownStatus = useRef(status);
  shownStatus.current = status;
  // A request whose recording is unconfirmed may exist under "Waiting for a signature" whatever filter is chosen, and
  // the server would record a second one, so the list is switched to that status (re-read if it is already showing).
  const showWaiting = () => {
    setOpen(null);
    if (shownStatus.current === "requested") newest.current(); else setStatus("requested");
  };

  if (view === "loading" || view === "off") return null;   // switched off: nothing of this page shows
  if (view === "failed") {
    return (
      <p className="max-w-5xl text-[14px] text-equinesync-graphite" role="status" data-testid="admin-testimonial-consents-error">
        {err} <button type="button" className="underline" onClick={() => load()}>Try again</button>
      </p>
    );
  }
  const heading = (
    <div className="mb-5">
      <Link to="/admin/portal/reports" className="text-[14px] text-equinesync-graphite/75 underline">Reports</Link>
      <h1 className="font-display text-2xl text-equinesync-graphite mt-1">Testimonial consents</h1>
    </div>
  );
  if (view === "refused") {
    return (
      <div className="max-w-5xl" data-testid="admin-testimonial-consents">
        {heading}
        <p className="text-[14px] text-equinesync-graphite break-words" data-testid="admin-testimonial-consents-refused">{refusal}</p>
      </div>
    );
  }
  return (
    <div className="max-w-5xl" data-testid="admin-testimonial-consents">
      {heading}
      <p className="text-[14px] text-equinesync-graphite/80 -mt-3 mb-5 max-w-3xl">
        Each testimonial needs the person's written consent to its exact words, the media, the channels, the audience
        and an end date, and it can be revoked at any time. A minor's needs the minor's own signature and a guardian's
        authorization. No payment or credit may be given in exchange for a testimonial. EquineSync publishes nothing
        from here: this is the record to check before any use.
      </p>
      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80" role="status" data-testid="admin-testimonial-consents-error">
          {err} <button type="button" className="underline" onClick={() => load()}>Try again</button>
        </div>
      )}
      {view === "ready" && (
        <>
          <div className="flex items-end gap-3 flex-wrap mb-3">
            <label className={`${LABEL} max-w-xs`}>Show
              <select className={FIELD} value={status} data-testid="admin-testimonial-consents-filter"
                onChange={(event) => { setStatus(event.target.value); setOpen(null); }}>
                {FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {!creating && (
              <button type="button" className={QUIET} onClick={() => setCreating(true)} data-testid="admin-testimonial-consents-new">Record a request</button>
            )}
          </div>
          {creating && (
            <RequestForm capture={capture} requestConfig={requestConfig} onClose={() => setCreating(false)} onChanged={() => newest.current()}
              onUnclear={showWaiting} />
          )}
          {Array.isArray(items) && <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
            {items.length === 0 && <div className="p-10 text-center text-[14px] text-equinesync-graphite/75" data-testid="admin-testimonial-consents-empty">Nothing here.</div>}
            {items.length >= 500 && <div className="px-4 py-2 text-[14px] text-equinesync-graphite/80" data-testid="admin-testimonial-consents-capped">Showing the newest 500.</div>}
            {items.map((row) => (
              <div key={row.id} className="border-b border-equinesync-graphite/5 last:border-b-0">
                <button type="button" onClick={() => setOpen(open === row.id ? null : row.id)} aria-expanded={open === row.id}
                  data-testid={`admin-testimonial-consent-row-${row.id}`}
                  className="w-full text-left px-4 py-3 hover:bg-equinesync-frost flex items-start justify-between gap-3 flex-wrap">
                  <span className="min-w-0">
                    <span className="block text-[14px] text-equinesync-graphite font-medium">{row.subject_name || "Unnamed account"}</span>
                    <span className="block text-[14px] text-equinesync-graphite/75">
                      {named(row.media, MEDIUM_LABEL)} · {named(row.channels, CHANNEL_LABEL)} · ends {fmtDate(row.ends_on)}
                      {row.minor_at_request ? " · a minor when requested" : ""}
                    </span>
                  </span>
                  <span className="text-[14px] text-equinesync-graphite/75 text-right">
                    <StatusLabel status={row.status} testid={`admin-testimonial-consent-status-${row.id}`} />
                    <span className="block mt-1">requested {fmtDate(row.created_at)}</span>
                  </span>
                </button>
                {open === row.id && <Detail id={row.id} capture={capture} requestConfig={requestConfig} onChanged={() => newest.current()} />}
              </div>
            ))}
          </div>}
        </>
      )}
    </div>
  );
}

const EMPTY = { testimonial: "", media: [], channels: [], audience: "", ends_on: "", incentive: "none", disclosure: "" };

export const requestBody = (person, form) => ({
  subject_user_id: person.id,
  testimonial: form.testimonial.trim(),
  media: form.media,
  channels: form.channels,
  audience: form.audience.trim(),
  ends_on: form.ends_on,
  incentive: form.incentive === "non_monetary" ? { type: "non_monetary", disclosure: form.disclosure.trim() } : { type: "none" },
});

function RequestForm({ capture, requestConfig, onClose, onChanged, onUnclear }) {
  const [query, setQuery] = useState("");
  const [found, setFound] = useState(null);
  const [person, setPerson] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [warnings, setWarnings] = useState([]);
  const gate = useRef(false);
  const set = (key) => (event) => { const value = event.target.value; setForm((before) => ({ ...before, [key]: value })); };
  const toggle = (key, value) => setForm((before) => ({
    ...before, [key]: before[key].includes(value) ? before[key].filter((v) => v !== value) : [...before[key], value] }));
  const ready = person && form.testimonial.trim() && form.media.length && form.channels.length && form.audience.trim()
    && form.ends_on && (form.incentive === "none" || form.disclosure.trim());

  const search = async (event) => {
    event.preventDefault();
    if (!query.trim() || busy) return;
    const current = capture();
    setNotice(null);
    try {
      const { data } = await api.get("/admin/portal/users", { ...requestConfig, params: { q: query.trim(), limit: 10 } });
      if (current()) setFound(Array.isArray(data?.items) ? data.items : []);
    } catch (error) {
      if (current()) setNotice(adminReadError(error, "People could not be searched."));
    }
  };

  const submit = async (event) => {
    event.preventDefault();
    if (!ready || gate.current) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setNotice(null); setWarnings([]);
    try {
      const { data } = await api.post(ROUTE, requestBody(person, form), requestConfig);
      if (!current()) return;
      toast.success("Request recorded.");
      setForm(EMPTY); setPerson(null); setFound(null); setQuery("");
      setWarnings(Array.isArray(data?.warnings) ? data.warnings : []);
      onChanged();
    } catch (error) {
      if (!current()) return;
      if (unclearAnswer(error)) {
        // Says only what is true if the waiting list then fails to load too; the list switches to it either way.
        setNotice("We couldn't confirm whether the request was recorded. Check the requests waiting for a signature "
          + "for this one before recording it again.");
        onUnclear();
      } else {
        setNotice(detailOf(error, "The request could not be recorded."));
      }
    } finally {
      if (current()) { gate.current = false; setBusy(false); }
    }
  };

  return (
    <div className="mb-4 rounded-xl border border-equinesync-graphite/10 bg-equine-surface p-4 space-y-3 max-w-2xl" data-testid="admin-testimonial-consents-form">
      <p className={NOTE}>
        The person sees the request on their Settings page in EquineSync and signs it there. EquineSync doesn't send them a
        message about it. The terms can't be changed once recorded; a change is a new request.
      </p>
      {person ? (
        <div className="flex items-center gap-3 flex-wrap" data-testid="admin-testimonial-consents-person">
          <span className="text-[14px] text-equinesync-graphite">For {person.full_name || "Unnamed account"}{person.email ? ` (${person.email})` : ""}</span>
          <button type="button" className={QUIET} disabled={busy} onClick={() => { setPerson(null); setFound(null); }}>Change</button>
        </div>
      ) : (
        <form onSubmit={search} className="flex items-end gap-2 flex-wrap">
          <label className={`${LABEL} flex-1 min-w-[220px]`}>Find the person by name or email
            <input className={FIELD} maxLength={200} value={query} onChange={(event) => setQuery(event.target.value)} data-testid="admin-testimonial-consents-search" />
          </label>
          <button type="submit" className={QUIET} disabled={!query.trim()} data-testid="admin-testimonial-consents-search-submit">Find</button>
        </form>
      )}
      {!person && found && (
        found.length === 0 ? <p className={NOTE}>No one matches.</p> : (
          <ul className="space-y-1" data-testid="admin-testimonial-consents-found">
            {found.map((u) => (
              <li key={u.id}>
                <button type="button" className="text-left text-[14px] text-equinesync-graphite underline" onClick={() => setPerson(u)}
                  data-testid={`admin-testimonial-consents-pick-${u.id}`}>
                  {u.full_name || "Unnamed account"}{u.email ? ` (${u.email})` : ""}
                </button>
              </li>
            ))}
          </ul>
        )
      )}
      <form onSubmit={submit} className="space-y-3">
        <label className={LABEL}>The testimonial, word for word
          <textarea className={FIELD} rows={3} maxLength={4000} value={form.testimonial} onChange={set("testimonial")} />
        </label>
        <fieldset>
          <legend className={LABEL}>Used as</legend>
          <div className="flex gap-4 flex-wrap mt-1">
            {MEDIA.map((m) => (
              <label key={m} className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
                <input type="checkbox" checked={form.media.includes(m)} onChange={() => toggle("media", m)} />{MEDIUM_LABEL[m]}
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset>
          <legend className={LABEL}>Used on</legend>
          <div className="flex gap-4 flex-wrap mt-1">
            {CHANNELS.map((c) => (
              <label key={c} className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
                <input type="checkbox" checked={form.channels.includes(c)} onChange={() => toggle("channels", c)} />{CHANNEL_LABEL[c]}
              </label>
            ))}
          </div>
        </fieldset>
        <label className={LABEL}>Audience
          <input className={FIELD} maxLength={500} value={form.audience} onChange={set("audience")} />
        </label>
        <label className={LABEL}>Ends on (after today, at most five years away)
          <input className={FIELD} type="date" value={form.ends_on} onChange={set("ends_on")} />
        </label>
        <fieldset>
          <legend className={LABEL}>Incentive (no payment or credit may be given in exchange for a testimonial)</legend>
          <div className="flex gap-4 flex-wrap mt-1">
            <label className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
              <input type="radio" name="incentive" checked={form.incentive === "none"} onChange={() => setForm((b) => ({ ...b, incentive: "none" }))} />None
            </label>
            <label className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
              <input type="radio" name="incentive" checked={form.incentive === "non_monetary"} onChange={() => setForm((b) => ({ ...b, incentive: "non_monetary" }))} />Non-monetary
            </label>
          </div>
        </fieldset>
        {form.incentive === "non_monetary" && (
          <label className={LABEL}>Describe it (the person sees this in the terms they sign)
            <textarea className={FIELD} rows={2} maxLength={1000} value={form.disclosure} onChange={set("disclosure")} />
          </label>
        )}
        <div className="flex gap-2 flex-wrap">
          <button type="submit" className={BUTTON} disabled={!ready || busy} data-testid="admin-testimonial-consents-save">{busy ? "Saving..." : "Record the request"}</button>
          <button type="button" className={QUIET} disabled={busy} onClick={onClose}>Close</button>
        </div>
      </form>
      {warnings.map((w) => <p key={w} className={NOTE} role="status" data-testid="admin-testimonial-consents-warning">{w}</p>)}
      {notice && <p className={NOTE} role="status" data-testid="admin-testimonial-consents-form-notice">{notice}</p>}
    </div>
  );
}

const markWords = (mark, verb) =>
  (mark ? `${verb} as "${mark.typed_name}" by the account ${mark.account_name || "with no name"}, ${fmtDateTime(mark.at)}` : null);

function Detail({ id, capture, requestConfig, onChanged }) {
  const [row, setRow] = useState(null);
  const [loadErr, setLoadErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const [reason, setReason] = useState("");
  const [check, setCheck] = useState({ medium: "quote", channel: "site", on: "" });
  const [result, setResult] = useState(null);
  const checking = useRef(0);   // only the newest check's answer shows, and a changed field clears it
  const forget = () => { checking.current += 1; setResult(null); };   // a check in flight is dropped too
  const pick = (key, value) => { forget(); setCheck((c) => ({ ...c, [key]: value })); };
  const gate = useRef(false);
  const path = `${ROUTE}/${encodeURIComponent(id)}`;

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(path, requestConfig);
      if (!current()) return;
      setRow(data && data.id === id ? data : null); setLoadErr(null);
    } catch (error) {
      if (current()) setLoadErr(detailOf(error, "This consent could not be loaded."));
    }
  }, [capture, requestConfig, path, id]);
  useEffect(() => { load(); }, [load]);

  const write = async (action, body, done) => {
    if (gate.current) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setNotice(null);
    try {
      await api.post(`${path}/${action}`, body, requestConfig);
      if (!current()) return;
      toast.success(done);
      // The record changed: an earlier check's answer (shown or still to come) was about the record before.
      setReason(""); setConfirmWithdraw(false); forget();
      await load();
      onChanged();
    } catch (error) {
      if (!current()) return;
      if (unclearAnswer(error)) { setNotice(UNCLEAR); forget(); await load(); onChanged(); }
      else {
        setNotice(detailOf(error, "That could not be saved."));
        if (error.response.status === 409) { setConfirmWithdraw(false); forget(); await load(); onChanged(); }
      }
    } finally {
      if (current()) { gate.current = false; setBusy(false); }
    }
  };

  const usable = async (event) => {
    event.preventDefault();
    const current = capture();
    const ticket = ++checking.current;
    // An empty date is the reader's own today: the server's default is the UTC date, a day ahead in the US evening.
    const asked = { ...check, on: check.on || localDay(), today: !check.on };
    const latest = () => current() && ticket === checking.current;
    setResult(null);
    try {
      const params = { medium: asked.medium, channel: asked.channel, on: asked.on };
      const { data } = await api.get(`${path}/usable`, { ...requestConfig, params });
      if (latest()) setResult(data && typeof data.usable === "boolean" ? { ...data, asked } : { error: "The check gave no answer." });
    } catch (error) {
      if (latest()) setResult({ error: detailOf(error, "The check could not be made.") });
    }
  };

  if (loadErr) return <div className="p-4 text-[14px] text-equinesync-graphite/80" role="status" data-testid={`admin-testimonial-consent-load-error-${id}`}>{loadErr}</div>;
  if (!row) return <div className="p-4 text-[14px] text-equinesync-graphite/75">Loading...</div>;
  const live = ["requested", "active"].includes(row.status);
  const unsigned = row.status === "requested" && !row.subject_signature && !row.guardian_authorization;
  const missing = Array.isArray(row.missing) ? row.missing : [];
  const guardianShown = row.minor_at_request || row.guardian_authorization || missing.some((m) => m.includes("guardian"));
  return (
    <div className="p-4 bg-equinesync-frost space-y-4" data-testid={`admin-testimonial-consent-detail-${id}`}>
      <blockquote className="text-[14px] text-equinesync-graphite whitespace-pre-wrap break-words border-l-2 border-equinesync-graphite/25 pl-3">{row.testimonial}</blockquote>
      <div className="grid gap-3 sm:grid-cols-3">
        <Fact label="Person">{row.subject_name}</Fact>
        <Fact label="Used as">{named(row.media, MEDIUM_LABEL)}</Fact>
        <Fact label="Used on">{named(row.channels, CHANNEL_LABEL)}</Fact>
        <Fact label="Audience">{row.audience}</Fact>
        <Fact label="Ends">{fmtDate(row.ends_on)}</Fact>
        <Fact label="Incentive">{incentiveWords(row.incentive)}</Fact>
      </div>
      {live && (
        <p className="text-[14px] text-equinesync-graphite" data-testid={`admin-testimonial-consent-in-force-${id}`}>
          {/* in_force checks status, signatures and standing now; the end date is the use check's, so it is named here too */}
          {row.in_force
            ? (row.ends_on && row.ends_on < localDay() ? "Signed, but its end date has passed." : "In force now.")
            : `Not in force${missing.length ? `: ${missing.map((m) => (m.startsWith("the stored") ? m : `missing ${m}`)).join("; ")}` : ""}.`}
        </p>
      )}
      <div className={`${NOTE} space-y-1`}>
        <p data-testid={`admin-testimonial-consent-signature-${id}`}>{markWords(row.subject_signature, "Signed") || "The person has not signed."}</p>
        {guardianShown && (
          <p data-testid={`admin-testimonial-consent-guardian-${id}`}>
            {markWords(row.guardian_authorization, "A guardian authorized it") || "No guardian has authorized it."}
          </p>
        )}
        {row.minor_at_request && <p>The person was a minor when this was requested. Whether they are a minor now is checked again at every step.</p>}
        {row.decision && <p>Declined by {BY[row.decision.role] || "the person"}, {fmtDateTime(row.decision.at)}{row.decision.reason ? `: ${row.decision.reason}` : "."}</p>}
        {row.revocation && <p>Revoked by {BY[row.revocation.role] || row.revocation.role}, {fmtDateTime(row.revocation.at)}{row.revocation.reason ? `: ${row.revocation.reason}` : "."}</p>}
      </div>
      {unsigned && (
        confirmWithdraw ? (
          <div className="flex items-center gap-2 flex-wrap">
            <span className={NOTE}>Withdraw this request? Nobody has signed it; it can't be signed afterwards.</span>
            <button type="button" className={BUTTON} disabled={busy} onClick={() => write("withdraw", undefined, "Request withdrawn.")}
              data-testid={`admin-testimonial-consent-withdraw-confirm-${id}`}>{busy ? "Saving..." : "Withdraw"}</button>
            <button type="button" className={QUIET} disabled={busy} onClick={() => setConfirmWithdraw(false)}>Keep it</button>
          </div>
        ) : (
          <button type="button" className={QUIET} disabled={busy} onClick={() => setConfirmWithdraw(true)} data-testid={`admin-testimonial-consent-withdraw-${id}`}>
            Withdraw request
          </button>
        )
      )}
      {live && (
        <form className="space-y-2 max-w-xl" data-testid={`admin-testimonial-consent-revoke-${id}`}
          onSubmit={(event) => { event.preventDefault(); if (reason.trim()) write("revoke", { reason: reason.trim() }, "Revocation recorded."); }}>
          <label className={LABEL}>Record a revocation given outside the app, such as by email or phone: who told you, how and when (required). It is final.
            <textarea className={FIELD} rows={2} maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <button type="submit" className={BUTTON} disabled={!reason.trim() || busy} data-testid={`admin-testimonial-consent-revoke-save-${id}`}>
            {busy ? "Saving..." : "Record revocation"}
          </button>
        </form>
      )}
      <form onSubmit={usable} className="flex items-end gap-2 flex-wrap" data-testid={`admin-testimonial-consent-usable-${id}`}>
        <label className={LABEL}>Check a use: medium
          <select className={FIELD} value={check.medium} onChange={(event) => pick("medium", event.target.value)}>
            {MEDIA.map((m) => <option key={m} value={m}>{MEDIUM_LABEL[m]}</option>)}
          </select>
        </label>
        <label className={LABEL}>Channel
          <select className={FIELD} value={check.channel} onChange={(event) => pick("channel", event.target.value)}>
            {CHANNELS.map((c) => <option key={c} value={c}>{CHANNEL_LABEL[c]}</option>)}
          </select>
        </label>
        <label className={LABEL}>On (today if empty)
          <input className={FIELD} type="date" value={check.on} onChange={(event) => pick("on", event.target.value)} />
        </label>
        <button type="submit" className={QUIET} data-testid={`admin-testimonial-consent-usable-submit-${id}`}>Check</button>
      </form>
      {result && (
        <div className={NOTE} role="status" data-testid={`admin-testimonial-consent-usable-result-${id}`}>
          {result.error ? result.error : (
            <>
              <p className="font-medium text-equinesync-graphite">
                {result.usable ? "Covered by this consent" : "Not covered by this consent"}: {MEDIUM_LABEL[result.asked.medium] || result.asked.medium}
                {" on "}{CHANNEL_LABEL[result.asked.channel] || result.asked.channel}, {result.asked.today ? `today (${fmtDate(result.asked.on)})` : fmtDate(result.asked.on)}.
              </p>
              {(result.reasons || []).length > 0 && <ul className="list-disc pl-5">{result.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
            </>
          )}
        </div>
      )}
      {notice && <p className={NOTE} role="status" data-testid={`admin-testimonial-consent-notice-${id}`}>{notice}</p>}
    </div>
  );
}
