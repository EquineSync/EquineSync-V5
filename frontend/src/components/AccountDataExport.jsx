// The person's own copy of their account records. GET /account/export assembles
// it in core/account_lifecycle.export_user_data and mutates nothing; the audit
// row it records (account.export_requested) is its only effect, which is why
// this card asks once per click rather than loading a preview first.
//
// Account.jsx is the only caller. Before this card the endpoint had none at
// all, so portability was the one thing the product described without offering
// a way to do it.
import React, { useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card } from "./Primitives";

const fileDate = (value) => {
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? date.toISOString().slice(0, 10) : null;
};

const readableTime = (value) => {
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? date.toISOString().replace("T", " ").slice(0, 16) + " UTC" : null;
};

export default function AccountDataExport({ className = "mt-6" }) {
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState(null);
  const [notice, setNotice] = useState(null);
  const gate = useRef(false);
  const { capture, requestConfig, locked } = useOperationalContext(() => {
    gate.current = false; setBusy(false); setReceipt(null); setNotice(null);
  });

  const download = async () => {
    if (gate.current || locked) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setNotice(null); setReceipt(null);
    try {
      const { data } = await api.get("/account/export", requestConfig);
      // A barn switch or a signed-out session between the ask and the answer
      // must not hand over a file built for the identity that asked, so the
      // save happens only while that identity still holds.
      if (!current()) return;
      if (!data?.generated_at || !data?.account) throw new Error("The export came back incomplete.");
      const stamp = fileDate(data.generated_at);
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      try {
        const link = document.createElement("a");
        link.href = url;
        link.download = stamp ? `equinesync-my-data-${stamp}.json` : "equinesync-my-data.json";
        document.body.appendChild(link); link.click(); link.remove();
      } finally {
        URL.revokeObjectURL(url);
      }
      // The note travels with the file, so what this card says about the file's
      // coverage comes from the same place that decided it, and cannot drift.
      setReceipt({ at: readableTime(data.generated_at), note: data.note });
      toast.success("Your data has been downloaded.");
    } catch (error) {
      if (!current()) return;
      setNotice([401, 403].includes(error?.response?.status)
        ? "Your session could not be confirmed. Sign in again, then ask for your data."
        : "Your data could not be prepared just now. Nothing was changed, so you can ask again.");
    } finally {
      if (current()) { setBusy(false); gate.current = false; }
    }
  };

  return (
    <Card className={className} data-testid="account-data-export">
      <h2 className="font-display text-2xl">Your data</h2>
      <p className="mt-2 text-sm text-equine-inkMuted">
        Download your own copy of your account records as a file you keep. It is built when you ask for it, so it is current, and asking changes nothing.
      </p>
      <button
        type="button"
        className="btn-secondary inline-flex mt-4"
        onClick={download}
        disabled={busy || locked}
        data-testid="account-data-export-download"
      >
        {busy ? "Preparing your data..." : "Download my data"}
      </button>
      {locked && (
        <p className="mt-3 text-sm text-equine-inkMuted" role="status">
          Your account or barn changed on this page. Reload it to ask for your data.
        </p>
      )}
      {notice && (
        <p className="mt-3 text-sm text-equine-clay break-words" role="status" data-testid="account-data-export-notice">
          {notice}
        </p>
      )}
      {receipt && (
        <div className="mt-3 text-sm text-equine-inkMuted break-words" role="status" data-testid="account-data-export-receipt">
          {receipt.at && <p>Prepared {receipt.at}.</p>}
          {receipt.note && <p className="mt-1">{receipt.note}</p>}
        </div>
      )}
    </Card>
  );
}
