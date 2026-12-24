// The website's demo request (FF-45-R004). Shown only when the server says the
// form is on; the lead goes to the CRM and EquineSync keeps no lead record.
import React, { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../lib/api";

const ROLE_LABELS = {
  barn_owner_or_manager: "Barn owner or manager",
  trainer: "Trainer",
  horse_owner: "Horse owner",
  rider_or_parent: "Rider or parent",
  service_provider: "Vet, farrier or other provider",
  other: "Something else",
};

// The server ignores a token younger than 3 s (bots post instantly), so a
// person's send waits until the token is at least this old.
export const leadFormTiming = { minTokenAgeMs: 4000 };
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// The consent words below, and their version. New words need a new version, added to CONSENT_VERSIONS in
// backend/routes/public_leads.py after the old ones, which stay: a page opened earlier still sends its own.
export const CONSENT_VERSION = "1";
export const CONSENT_WORDS = "EquineSync may contact me about a demo. See the privacy policy.";

const EMPTY = { name: "", email: "", phone: "", barn_name: "", role: "", horse_count: "", message: "", consent: false, company_website: "" };

export default function LeadForm() {
  const { pathname } = useLocation();
  const [form, setForm] = useState(null);
  const [tokenAt, setTokenAt] = useState(0);
  const [values, setValues] = useState(EMPTY);
  const [state, setState] = useState("idle");
  const [error, setError] = useState("");

  // The form token expires after two hours; refresh it while the page is open.
  useEffect(() => {
    let alive = true;
    const load = () => api.get("/public/lead-form")
      .then((r) => { if (alive) { setForm(r.data?.enabled ? r.data : null); setTokenAt(Date.now()); } }).catch(() => {});
    load();
    const id = setInterval(load, 60 * 60 * 1000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  if (!form) return null;

  const set = (key) => (e) => setValues((v) => ({ ...v, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (!values.consent) { setError("Please agree to be contacted about EquineSync."); return; }
    setState("sending");
    const wait = tokenAt + leadFormTiming.minTokenAgeMs - Date.now();
    if (wait > 0) await pause(wait);
    try {
      await api.post("/public/leads", {
        name: values.name, email: values.email, role: values.role, consent: true, form_token: form.form_token,
        phone: values.phone || null, barn_name: values.barn_name || null, message: values.message || null,
        horse_count: values.horse_count === "" ? null : Number(values.horse_count),
        company_website: values.company_website || null,
        // Only a server that lists the wordings accepts these two; an older one refuses any field it does not know.
        ...(Array.isArray(form.consent_versions) ? { consent_version: CONSENT_VERSION, source_page: pathname } : {}),
      });
      setState("sent");
    } catch (err) {
      setState("idle");
      if (err?.response?.data?.detail?.code === "form_expired") {
        // Nothing was sent: fetch a fresh form token and ask again.
        try {
          const r = await api.get("/public/lead-form");
          if (!r.data?.enabled) throw new Error("off");
          setForm(r.data);
          setTokenAt(Date.now());
          setError("This form timed out. Please send it again.");
        } catch {
          setError("This form timed out. Please reload the page and send it again.");
        }
        return;
      }
      if (err?.response?.data?.detail?.code === "consent_wording_changed") {
        // Nothing was sent, and what was typed stays on the page.
        setError("This form has changed since the page opened. Please reload the page and send it again.");
        return;
      }
      setError(err?.response?.status === 429 ? "Too many requests. Please try again later."
        : "We couldn't send that. Check the fields and try again.");
    }
  };

  if (state === "sent") {
    return (
      <section className="bg-equine-frost py-20 px-6 md:px-12" data-testid="lead-form-sent">
        <div className="max-w-2xl mx-auto text-equine-ink" role="status">
          <h2 className="font-display text-3xl mb-3">Thank you</h2>
          <p className="text-equine-inkMuted">We'll be in touch about a demo.</p>
        </div>
      </section>
    );
  }

  // Light ground (Lilac air): a field border of 3.78:1 against white (WCAG 1.4.11).
  const field = "mt-1 w-full rounded-lg bg-white border border-equine-field px-3 py-2 text-equine-ink";
  return (
    <section className="bg-equine-frost py-20 px-6 md:px-12" aria-labelledby="lead-form-title" data-testid="lead-form">
      <form className="max-w-2xl mx-auto text-equine-ink space-y-4" onSubmit={submit} noValidate>
        <h2 id="lead-form-title" className="font-display text-3xl">Request a demo</h2>
        <label className="block">Your name<input className={field} required maxLength={120} value={values.name} onChange={set("name")} autoComplete="name" /></label>
        <label className="block">Email<input className={field} type="email" required maxLength={254} value={values.email} onChange={set("email")} autoComplete="email" /></label>
        <label className="block">Phone (optional)<input className={field} type="tel" maxLength={40} value={values.phone} onChange={set("phone")} autoComplete="tel" /></label>
        <label className="block">I am a
          <select className={field} required value={values.role} onChange={set("role")}>
            <option value="">Choose one</option>
            {form.roles.map((role) => <option key={role} value={role}>{ROLE_LABELS[role] || role}</option>)}
          </select>
        </label>
        <label className="block">Barn or business (optional)<input className={field} maxLength={160} value={values.barn_name} onChange={set("barn_name")} autoComplete="organization" /></label>
        <label className="block">Number of horses (optional)<input className={field} type="number" min={0} max={10000} value={values.horse_count} onChange={set("horse_count")} /></label>
        <label className="block">Anything we should know (optional)<textarea className={field} maxLength={2000} rows={4} value={values.message} onChange={set("message")} /></label>
        {/* Left empty by people; filled in by bots. */}
        <div aria-hidden="true" style={{ position: "absolute", left: "-10000px", width: 1, height: 1, overflow: "hidden" }}>
          <label>Company website<input tabIndex={-1} autoComplete="off" value={values.company_website} onChange={set("company_website")} /></label>
        </div>
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={values.consent} onChange={set("consent")} data-testid="lead-form-consent" />
          <span data-testid="lead-form-consent-words">EquineSync may contact me about a demo. See the <Link to="/privacy" className="underline">privacy policy</Link>.</span>
        </label>
        {error && <p role="alert" className="text-equine-clay" data-testid="lead-form-error">{error}</p>}
        <button type="submit" className="btn-primary" disabled={state === "sending"} data-testid="lead-form-submit">
          {state === "sending" ? "Sending…" : "Request a demo"}
        </button>
      </form>
    </section>
  );
}
