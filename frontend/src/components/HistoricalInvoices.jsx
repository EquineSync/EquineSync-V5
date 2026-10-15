import React, { useEffect, useState } from "react";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

export default function HistoricalInvoices() {
  const { user } = useAuth();
  const [state, setState] = useState(null), [attempt, setAttempt] = useState(0), [locked, setLocked] = useState(false);
  const barn = activeBarn.get() || user?.barn_id;
  const identity = `${user?.id}:${barn}:${user?.role}`;
  useEffect(() => registerRecoveryLifecycle({ seal: async () => { setState(null); setLocked(true); return true; } }), []);
  useEffect(() => { let active = true; setState(null); if (locked) return undefined;
    api.get("/billing/my-history", { _expectedUser: user?.id, _expectedBarn: barn }).then(({ data }) => { if (!Array.isArray(data)) throw new Error(); if (active) setState({ identity, rows: data }); }).catch(() => { if (active) setState({ identity, error: true }); });
    return () => { active = false; };
  }, [identity, attempt, locked, user?.id, barn]);
  if (locked) return <p>Historical invoices are locked. Reopen after signing in.</p>;
  if (!state || state.identity !== identity) return <p role="status">Checking historical invoice access…</p>;
  if (state.error) return <p>Historical invoices are unavailable. <button onClick={() => setAttempt(v => v + 1)}>Retry</button></p>;
  if (!state.rows.length) return null;
  return <section className="my-6"><h2 className="font-display text-2xl">Historical invoices shared with you</h2><p>These records are read only. Historical access does not authorize a payment.</p>{state.rows.map(row => <article className="border rounded p-4 my-3" key={`${row.barn_id}:${row.id}`}><h3>{row.invoice_number || row.id}</h3><p>{row.currency || "USD"} {row.total} · {row.status}</p><p>Due: {row.due_date || "Not recorded"}</p><ul>{(row.items || []).map((item, i) => <li key={i}>{item.description} · {item.amount ?? item.unit_amount}</li>)}</ul></article>)}</section>;
}
