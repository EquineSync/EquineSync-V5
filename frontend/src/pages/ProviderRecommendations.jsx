// Providers Phase 4a (founder 14b, 20a-20c): a provider recommends a change on a horse they serve, follows its status
// and may withdraw it while it's open. It never changes the horse's care by itself: the owner side decides, and barn
// management too where barn staff carry it out. The server says whether this is on (PROVIDER_FEATURES=
// provider_recommendations): off, every route is 404 and this page says it isn't available.
import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

const URL = "/service-provider/recommendations";
const STATUS = { open: ["neutral", "Waiting for a decision"], accepted: ["success", "Accepted"],
  declined: ["warning", "Declined"], withdrawn: ["neutral", "Withdrawn"],
  merged: ["neutral", "Combined with your other one after a horse merge"] };
const FIELD = "w-full rounded-md border border-equine-hairline bg-equine-surface px-3 py-2 text-sm text-equine-ink";
const LABEL = "block text-sm text-equine-ink";
const EMPTY = { horse_id: "", kind: "", text: "", name: "", dosage: "", frequency: "", start_date: "" };
const detail = (error, fallback) => {
  const d = error?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
};

export default function ProviderRecommendations() {
  const [state, setState] = useState({ loading: true });
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);

  const load = useCallback(async () => {
    try {
      const [center, mine] = await Promise.all([api.get("/service-provider/operating-center"), api.get(URL)]);
      setState({ loading: false, horses: center.data?.shared_horses || [], items: mine.data?.items || [],
                 kinds: mine.data?.kinds || [] });
    } catch (error) {
      setState({ loading: false, off: error?.response?.status === 404, failed: error?.response?.status !== 404 });
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const medication = form.kind === "medication";
  const ready = form.horse_id && form.kind
    && (medication ? form.name.trim() && form.dosage.trim() && form.frequency.trim() : form.text.trim());
  const set = (key) => (event) => { setForm({ ...form, [key]: event.target.value }); setNotice(null); };

  const submit = async (event) => {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    try {
      const med = medication ? Object.fromEntries(Object.entries({ name: form.name, dosage: form.dosage,
        frequency: form.frequency, start_date: form.start_date }).filter(([, v]) => v.trim()).map(([k, v]) => [k, v.trim()])) : null;
      await api.post(URL, { horse_id: form.horse_id, kind: form.kind, text: form.text.trim() || null,
                            ...(medication ? { medication: med } : {}) });
      setForm(EMPTY);
      setNotice({ tone: "ok", text: "Sent. Nothing changes until it's accepted." });
      await load();
    } catch (error) {
      setNotice({ tone: "problem", text: detail(error, "That couldn't be sent. Try again.") });
    } finally {
      setBusy(false);
    }
  };

  const withdraw = async (item) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.post(`${URL}/${encodeURIComponent(item.id)}/withdraw`);
      await load();
    } catch (error) {
      setNotice({ tone: "problem", text: detail(error, "That couldn't be withdrawn. Try again.") });
      await load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-3xl mx-auto px-4 py-6 space-y-5" data-testid="provider-recommendations">
      {/* FF-07-R009: a way back, not a new visit, so Home offers no Back to this page. */}
      <Link to="/dashboard/service-provider" state={{ appBack: true }} className="text-sm text-equine-inkMuted" data-testid="recommendations-back">
        Back to Home
      </Link>
      <PageHeader title="Recommendations" subtitle="Recommend a change to a horse's care. Nothing changes until it's accepted." />
      {state.loading && <p className="text-sm text-equine-inkMuted">Loading...</p>}
      {state.off && <Card hover={false}><p className="text-sm text-equine-inkMuted" data-testid="recommendations-off">Recommendations aren't available yet.</p></Card>}
      {state.failed && (
        <Card hover={false}>
          <p className="text-sm text-equine-clay" role="status">Recommendations couldn't be loaded.</p>
          <button type="button" className="btn-secondary mt-3" onClick={load}>Try Again</button>
        </Card>
      )}
      {state.items && (
        <>
          <Card hover={false}>
            <form className="space-y-3" onSubmit={submit} data-testid="recommendation-form">
              <label className={LABEL}>Horse
                <select className={FIELD} value={form.horse_id} onChange={set("horse_id")} data-testid="recommendation-horse">
                  <option value="">Choose a horse</option>
                  {state.horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name}</option>)}
                </select>
              </label>
              <label className={LABEL}>What it's about
                <select className={FIELD} value={form.kind} onChange={set("kind")} data-testid="recommendation-kind">
                  <option value="">Choose one</option>
                  {state.kinds.map((kind) => <option key={kind.value} value={kind.value}>{kind.label}</option>)}
                </select>
              </label>
              {state.kinds.find((kind) => kind.value === form.kind)?.barn_decides && (
                <p className="text-sm text-equine-inkMuted" data-testid="recommendation-barn-decides">
                  Barn staff carry this out, so barn management decides too, as well as the horse's owner.
                </p>
              )}
              {medication && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className={LABEL}>Medication<input className={FIELD} maxLength={200} value={form.name} onChange={set("name")} data-testid="recommendation-med-name" /></label>
                  <label className={LABEL}>Dosage<input className={FIELD} maxLength={200} value={form.dosage} onChange={set("dosage")} placeholder="1 g" data-testid="recommendation-med-dosage" /></label>
                  <label className={LABEL}>How often<input className={FIELD} maxLength={200} value={form.frequency} onChange={set("frequency")} data-testid="recommendation-med-frequency" /></label>
                  <label className={LABEL}>Start date<input type="date" className={FIELD} value={form.start_date} onChange={set("start_date")} data-testid="recommendation-med-start" /></label>
                </div>
              )}
              <label className={LABEL}>{medication ? "Notes (optional)" : "Your recommendation"}
                <textarea className={FIELD} rows={3} maxLength={2000} value={form.text} onChange={set("text")} data-testid="recommendation-text" />
              </label>
              {notice && <p className={`text-sm ${notice.tone === "problem" ? "text-equine-clay" : "text-equine-ink"}`} role="status" data-testid="recommendation-notice">{notice.text}</p>}
              <button type="submit" className="btn-secondary" disabled={!ready || busy} data-testid="recommendation-send">{busy ? "Sending..." : "Send Recommendation"}</button>
            </form>
          </Card>
          <Card hover={false}>
            <h2 className="font-display text-xl text-equine-ink mb-2">Yours</h2>
            {state.items.length === 0 ? (
              <p className="text-sm text-equine-inkMuted" data-testid="recommendations-empty">You haven't sent any yet.</p>
            ) : (
              <ul>
                {state.items.map((item) => {
                  const [tone, label] = STATUS[item.status] || ["neutral", item.status];
                  return (
                    <li key={item.id} className="border-t border-equine-hairline pt-3 mt-3 first:border-t-0 first:pt-0 first:mt-0" data-testid={`recommendation-${item.id}`}>
                      <div className="flex items-start justify-between gap-3 flex-wrap">
                        <div className="min-w-0">
                          <div className="text-equine-ink break-words">{item.horse_name} · {item.kind_label}</div>
                          {item.medication && <div className="text-sm text-equine-inkMuted break-words">{[item.medication.name, item.medication.dosage, item.medication.frequency].filter(Boolean).join(" · ")}</div>}
                          {item.text && <p className="text-sm text-equine-ink whitespace-pre-wrap break-words mt-1">{item.text}</p>}
                          {item.on_medication_list && <p className="text-sm text-equine-inkMuted mt-1" data-testid={`recommendation-on-list-${item.id}`}>The barn added it to its medication list.</p>}
                          {item.decline_explanation && <p className="text-sm text-equine-ink mt-1" data-testid={`recommendation-why-${item.id}`}>Their reason: {item.decline_explanation}</p>}
                        </div>
                        <StatusPill tone={tone}>{label}</StatusPill>
                      </div>
                      {item.status === "open" && (
                        <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => withdraw(item)} data-testid={`recommendation-withdraw-${item.id}`}>Withdraw</button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
