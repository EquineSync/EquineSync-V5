import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Download, Trash2 } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { api, tokens } from "../lib/api";
import { isNativeShell } from "../lib/nativeShell";
import { offlineAware, useOnline } from "../lib/onlineRequired";
import { Card, PageHeader } from "../components/Primitives";
import OnlineRequiredNote from "../components/OnlineRequiredNote";
import PracticePhotoConsents from "../components/PracticePhotoConsents";
import SessionsCard from "../components/SessionsCard";

// Founder, 12 Nov 2026: "Yes, downloads and account cancelation should be functional", and "No refund to be issues
// for early cancelation, but they will not be billed for the next subscription cycle." The legal page sends people
// here (Settings, Your Data, Delete Account). The page sits under /settings, which PaymentGate lets an owner with no
// paid plan reach (lib/paymentGatePaths.js), and every call it makes is on routes/account.py or routes/auth.py, which
// no payment gate covers. The server decides who may delete and what a deletion cancels (GET /account/deletion-check).
export const CONFIRM_WORD = "DELETE";
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";

const detailOf = (err) => err?.response?.data?.detail;
const messageOf = (err, fallback) => {
  const detail = detailOf(err);
  if (detail && typeof detail === "object" && detail.message) return detail.message;
  return typeof detail === "string" ? detail : fallback;
};

const saveJson = (data, name) => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  try {
    const link = document.createElement("a");
    link.href = url; link.download = name;
    link.click();
  } finally { URL.revokeObjectURL(url); }
};

function DownloadCard() {
  // #1587 PR 4: agreements to the Terms a guardian gave for a child are in the file only once guardian_terms is on (or
  // was), so the list names them only then; /auth/me says so.
  const { user } = useAuth();
  const guardianTerms = Boolean(user?.guardian_terms);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const native = isNativeShell();

  const download = async () => {
    if (gate.current) return;
    gate.current = true; setBusy(true); setError("");
    try {
      const { data } = await api.get("/account/export");
      saveJson(data, `equinesync-your-data-${new Date().toISOString().slice(0, 10)}.json`);
      toast.success("Your download is ready.");
    } catch (err) {
      setError(messageOf(err, "Your data could not be downloaded. Please try again."));
    } finally { gate.current = false; setBusy(false); }
  };

  return (
    <Card data-testid="your-data-download">
      <h2 className="font-display text-2xl">Download Your Data</h2>
      <p className="mt-2 text-sm text-equine-inkMuted" data-testid="your-data-download-contents">
        A JSON file of your account details; the records about you in your current barn: your profile, your guardian
        links, incidents you reported, and your own activity log; and, wherever they are kept, your bills, subscription
        history, rider health records, tack, recurring orders, saved report settings
        {guardianTerms ? ", agreements to the Terms you gave for a child or that a guardian gave for you" : ""} and, if
        you are a provider, your licence checks. Messages are not included. We record that you asked for it.
      </p>
      {native ? (
        <p className="mt-4 text-sm text-equine-inkMuted" data-testid="your-data-download-native">
          This app cannot save files yet. Open EquineSync in a web browser and sign in to download your data.
        </p>
      ) : (
        <button type="button" onClick={download} disabled={busy} aria-busy={busy} data-testid="your-data-download-btn"
          className="btn-secondary inline-flex items-center gap-2 mt-4 disabled:opacity-50">
          <Download className="w-4 h-4" aria-hidden="true" /> {busy ? "Preparing…" : "Download Your Data"}
        </button>
      )}
      {error && <p role="alert" className="mt-4 text-sm text-equine-clay">{error}</p>}
    </Card>
  );
}

function DeleteCard() {
  const { logout } = useAuth();
  const navigate = useNavigate();
  const [check, setCheck] = useState(null);
  const [preview, setPreview] = useState(null);
  const [checkFailed, setCheckFailed] = useState(false);
  const [typed, setTyped] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState(null);
  // 21f: what the server said about a refusal that already changed something (a plan cancelled before a hold was
  // found), kept above the page's blocked message after the check is read again.
  const [notice, setNotice] = useState(null);
  const busy = useRef(false);
  // FF-03-R008: deleting needs a connection, so it is turned off, with the reason, while there is none.
  const online = useOnline();

  const load = useCallback(async () => {
    setCheckFailed(false);
    try {
      // What is removed, ended, kept and held is shown before the person types DELETE (FF-43-R002): without it, no
      // button. The words come from the server, beside the code they describe (core/account_lifecycle.py).
      const [{ data }, { data: shown }] = await Promise.all([
        api.get("/account/deletion-check"), api.get("/account/deletion-preview")]);
      // A preview with nothing in it is no preview: the person would delete without being told what happens.
      if (!Array.isArray(shown?.sections) || !shown.sections.length) throw new Error("empty deletion preview");
      setCheck(data);
      setPreview(shown.sections);
    } catch {
      setCheckFailed(true);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const plans = check?.plans_to_cancel || [];
  const stores = check?.store_subscriptions || [];
  const ready = typed.trim() === CONFIRM_WORD && (!stores.length || acknowledged);

  const remove = async (event) => {
    event.preventDefault();
    if (busy.current || !ready || !online) return;
    busy.current = true; setDeleting(true); setError(null);
    try {
      await api.post("/account/delete", { confirm: true, acknowledge_store_subscription: stores.length > 0 && acknowledged });
    } catch (err) {
      busy.current = false; setDeleting(false);
      if (detailOf(err)?.code === "account_deletion_unavailable") {
        // 21f: read the check again, so the page shows why in place of the form and a retry sends nothing more. When
        // a plan was already cancelled, the server's own words (no refund) stay on the page (review of #1492).
        setError(null); setTyped("");
        const next = detailOf(err)?.plans_cancelled ? messageOf(err, null) : null;
        setNotice((kept) => next ?? kept);   // the no-refund words stay once shown (review of #1492)
        load();
        return;
      }
      setError({ code: detailOf(err)?.code,
                 message: offlineAware(err, messageOf(err, "Your account could not be deleted. Please try again or contact support.")) });
      return;
    }
    // The account is gone and its sessions are revoked: sign out on this device, and clear it here even if the
    // sign-out's own calls fail now that the account no longer exists.
    try { await logout(); } catch { /* the local clear below still runs */ }
    tokens.clear();
    toast.success("Your account has been deleted.");
    navigate("/login", { replace: true });
  };

  let body;
  if (checkFailed) {
    body = <p role="alert" className="mt-2 text-sm text-equine-clay">
      We could not check your account just now. <button type="button" className="underline" onClick={load}>Try again</button>
    </p>;
  } else if (!check) {
    body = <p className="mt-2 text-sm text-equine-inkMuted">Checking your account…</p>;
  } else if (check.decision !== "allow") {
    body = <p className="mt-2 text-sm text-equine-inkMuted" data-testid="your-data-delete-blocked">{check.message}</p>;
  } else {
    body = <>
      <p className="mt-2 text-sm text-equine-inkMuted">
        Deleting your account signs you out everywhere. This cannot be undone. Download your data first if you want a
        copy.
      </p>
      <div className="mt-3 space-y-3" data-testid="your-data-delete-preview">
        {(preview || []).map((section) => (
          <div key={section.kind} data-testid={`your-data-preview-${section.kind}`}>
            <h3 className="text-sm font-medium">{section.title}</h3>
            <ul className="mt-1 list-disc pl-5 text-sm text-equine-inkMuted space-y-1">
              {section.items.map((item) => <li key={item}>{item}</li>)}
            </ul>
          </div>
        ))}
      </div>
      {plans.length > 0 && (
        <p className="mt-3 text-sm text-equine-inkMuted" data-testid="your-data-plan-cancel">
          Deleting also cancels your EquineSync plan now. You will not be billed again, and there is no refund for the
          time left in this billing period.
        </p>
      )}
      <form onSubmit={remove} className="mt-4">
        {stores.length > 0 && (
          <label className="flex items-start gap-2 mb-4 text-sm text-equine-inkMuted" data-testid="your-data-store-warning">
            <input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)}
              disabled={deleting} className="mt-1" data-testid="your-data-store-ack" />
            <span>
              Your subscription through {stores.map((s) => s.manage_through).join(" and ")} keeps charging until you
              cancel it there. Deleting your account does not cancel it. I understand.
            </span>
          </label>
        )}
        <label htmlFor="your-data-confirm" className="block text-sm text-equine-inkMuted">Type {CONFIRM_WORD} to confirm</label>
        <input id="your-data-confirm" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off"
          autoCapitalize="characters" autoCorrect="off" spellCheck={false} disabled={deleting}
          data-testid="your-data-confirm" className={`${input} mt-2 max-w-xs`} />
        <button type="submit" disabled={deleting || !ready || !online} aria-busy={deleting} data-testid="your-data-delete"
          className="btn-secondary inline-flex items-center gap-2 mt-4 text-equine-clay border-equine-clay/60 disabled:opacity-50">
          <Trash2 className="w-4 h-4" aria-hidden="true" /> {deleting ? "Deleting…" : "Delete My Account"}
        </button>
        {!online && <OnlineRequiredNote testId="your-data-delete-online-required" className="mt-3 max-w-xl" />}
      </form>
      {error && (
        <p role="alert" className="mt-4 text-sm text-equine-clay" data-testid="your-data-delete-error">
          {error.message}
          {error.code === "subscription_cancel_failed" && <> <Link to="/billing/subscription" className="underline">Go to My Membership</Link></>}
        </p>
      )}
    </>;
  }

  return (
    <Card className="mt-6 !border-equine-clay/30" data-testid="your-data-delete-card">
      <h2 className="font-display text-2xl">Delete Account</h2>
      {notice && <p role="alert" className="mt-2 text-sm text-equine-clay" data-testid="your-data-delete-notice">{notice}</p>}
      {body}
    </Card>
  );
}

export default function YourData() {
  return (
    <div data-testid="your-data-page">
      <PageHeader eyebrow="Settings · Account" title="Your Data" subtitle="Download your data, sign out everywhere, or delete your account." />
      <DownloadCard />
      <SessionsCard />
      <PracticePhotoConsents />
      <DeleteCard />
    </div>
  );
}
