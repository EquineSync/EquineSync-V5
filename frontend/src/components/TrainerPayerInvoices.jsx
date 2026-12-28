import React, { useEffect, useRef, useState } from "react";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useSetupPageScope from "../hooks/useSetupPageScope";
import { refusalText } from "../lib/recordWrites";
import OnlineRequiredNote from "./OnlineRequiredNote";
import { offlineAware, useOnline } from "../lib/onlineRequired";

const RETURN_RECHECK_DELAY_MS = 5000;
const RETURN_RECHECK_LIMIT = 6;
// Payer rows expose settlement through the authorized financial projection.
const awaitingStatus = row => ["open", "overdue", "pending"].includes(row.status)
  && !["settled", "returned", "failed", "expired"].includes(row.financial_projection?.settlement_status);

export default function TrainerPayerInvoices({ checkingPayment = false }) {
  const { user } = useAuth();
  const barn = activeBarn.get() || user?.barn_id;
  return <TrainerPayerWorkspace key={JSON.stringify([user?.id, barn, user?.role, user?.minor_status, checkingPayment])}
    user={user} barn={barn} checkingPayment={checkingPayment} />;
}

function TrainerPayerWorkspace({ user, barn, checkingPayment }) {
  const [state, setState] = useState(null), [busy, setBusy] = useState(false);
  const actions = useRef(null);
  const scope = useSetupPageScope(user, barn, () => setState(null));
  const {capture,current,config,locked} = scope;
  useEffect(() => {
    const epoch = capture(); let mounted = true, timer, loading = false, checks = 0, revision = 0;
    let pending = false, stopped = !checkingPayment;
    const paymentActivity = new Set();
    const valid = () => mounted && current(epoch);
    if (locked) return undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (valid() && pending && !stopped && checks < RETURN_RECHECK_LIMIT && !paymentActivity.size) {
        timer = setTimeout(() => load(true), RETURN_RECHECK_DELAY_MS);
      }
    };
    const load = async (automatic = false) => {
      if (!valid() || loading || paymentActivity.size) return;
      clearTimeout(timer);
      if (automatic) checks += 1;
      loading = true; setBusy(true);
      try {
        const {data} = await api.get("/billing/trainer-invoices", config);
        if (!Array.isArray(data)) throw new Error();
        if (!valid()) return;
        const rows = data.filter(row => row.owner_id === user?.id);
        pending = rows.some(awaitingStatus);
        // A URL is only a reason to read. Only current server rows can say paid.
        if (!pending) stopped = true;
        setState({ rows, revision: ++revision, checking: pending && !stopped && checks < RETURN_RECHECK_LIMIT });
      } catch {
        if (valid()) { stopped = true; setState({ error: true }); }
      } finally {
        loading = false;
        if (valid()) { setBusy(false); schedule(); }
      }
    };
    actions.current = {
      refresh: () => load(),
      beginPayment: id => {
        if (!valid() || loading || paymentActivity.has(id)) return false;
        clearTimeout(timer); paymentActivity.add(id); setBusy(true); return true;
      },
      endPayment: id => {
        paymentActivity.delete(id);
        if (valid()) { setBusy(loading || !!paymentActivity.size); schedule(); }
      },
    };
    setState(null); load();
    return () => { mounted = false; clearTimeout(timer); actions.current = null; };
  }, [capture,current,config,locked,checkingPayment,user?.id]);
  if (locked) return null;
  if (!state) return <p role="status">Checking trainer invoices…</p>;
  if (state.error) return <p role="alert">Trainer invoice status is unavailable. Check again before making another payment. <button disabled={busy} onClick={() => actions.current?.refresh()}>Refresh Status</button></p>;
  if (!state.rows.length) return null;
  return <section className="my-6"><h2 className="font-display text-2xl">Trainer Invoices</h2><p>Invoices issued under your accepted training or lesson agreement.</p><button type="button" className="btn-secondary" disabled={busy} onClick={() => actions.current?.refresh()}>Refresh Status</button>{state.checking && <p role="status">Checking for bill updates.</p>}{checkingPayment && !state.checking && state.rows.some(awaitingStatus) && <p role="status">Automatic checks have stopped. Refresh status to check for bill updates.</p>}{state.rows.map(row => <article key={row.id} className="border rounded p-4 my-3"><h3 className="break-all">Invoice {row.invoice_number || row.id}</h3><p>{row.service_from}–{row.service_through} · Due {row.due_date}</p><p>Original service amount: {row.currency} {Number(row.total).toFixed(2)} · {row.status}</p>{row.financial_projection?.collectable && Number.isSafeInteger(row.financial_projection?.quote?.buyer_price_cents) ? <p className="font-semibold" data-testid={`trainer-invoice-payable-${row.id}`}>Current price including the platform service fee: {row.currency} {(row.financial_projection.quote.buyer_price_cents/100).toFixed(2)}</p> : <p>{row.financial_projection?.collection_hold ? "Payment requires review before a payable price can be confirmed." : "No current payment due."}</p>}<p>Remaining service amount: {Number.isSafeInteger(row.financial_projection?.remaining_service_amount_cents) ? (row.financial_projection.remaining_service_amount_cents / 100).toFixed(2) : "Needs review"}</p>{row.financial_projection?.collection_hold && <p role="note">{row.financial_projection.collection_hold}</p>}<ul>{(row.items || []).map((item,index)=><li key={index}>{item.description} · {item.amount}</li>)}</ul><TrainerInvoicePayment key={`${row.id}:${state.revision}`} invoice={row} scope={scope} actions={actions} refreshing={busy} /></article>)}</section>;
}


function TrainerInvoicePayment({invoice,scope,actions,refreshing}) {
  const [preview,setPreview]=useState(null),[rail,setRail]=useState("card"),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const gate=useRef(false), live=useRef(true);
  // FF-03-R008: paying needs a connection, so both buttons are turned off, with the reason, while there is none.
  const online=useOnline();
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const current = epoch => live.current && scope.current(epoch);
  const read=async()=>{if(gate.current||scope.locked||!actions.current?.beginPayment(invoice.id))return;gate.current=true;setBusy(true);setError("");const epoch=scope.capture();try{const {data}=await api.get(`/billing/trainer-invoices/${invoice.id}/payment-preview`,scope.config);if(current(epoch))setPreview(data);}catch(failure){if(current(epoch))setError(typeof failure?.response?.data?.detail==="string"?failure.response.data.detail:"Payment details are unavailable.");}finally{if(current(epoch)){gate.current=false;setBusy(false);actions.current?.endPayment(invoice.id);}}};
  const pay=async()=>{if(gate.current||scope.locked||!online||!preview?.collectable||!actions.current?.beginPayment(invoice.id))return;gate.current=true;setBusy(true);setError("");const epoch=scope.capture();try{const {data}=await api.post(`/billing/trainer-invoices/${invoice.id}/checkout`,{payment_rail:rail},scope.config);if(current(epoch)&&data?.url)window.location.assign(data.url);}catch(failure){if(current(epoch)){setPreview(null);setError(offlineAware(failure,refusalText(failure,"Payment outcome is unconfirmed. Check the invoice before trying again.")));}}finally{if(current(epoch)){gate.current=false;setBusy(false);actions.current?.endPayment(invoice.id);}}};
  if(scope.locked)return null;
  const quote=preview?.financial_projection?.quote;
  return <div className="mt-3">{error&&<p role="alert">{error}</p>}<button className="btn-secondary" disabled={busy||refreshing||!online} onClick={read}>Review Payment</button>{preview&&<><p>{preview.collection_hold}</p>{preview.collectable&&quote&&<><label>Payment method<select value={rail} disabled={busy||refreshing} onChange={event=>setRail(event.target.value)}>{(preview.payment_options?.rails||[]).map(option=><option key={option.rail} value={option.rail}>{option.label}</option>)}</select></label><p>Price including the platform service fee: ${((rail==="bank_transfer"?quote.ach_price_cents:quote.buyer_price_cents)/100).toFixed(2)}</p>{rail==="bank_transfer"&&<p>Bank transfers remain pending until settlement. A returned transfer carries the disclosed $25 fee.</p>}<button className="btn-primary" disabled={busy||refreshing||!online} onClick={pay}>Continue to Secure Payment</button></>}</>}{!online&&<OnlineRequiredNote testId={`trainer-invoice-online-required-${invoice.id}`} className="mt-2"/>}</div>;
}
