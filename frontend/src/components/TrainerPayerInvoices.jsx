import React, { useEffect, useRef, useState } from "react";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useSetupPageScope from "../hooks/useSetupPageScope";

export default function TrainerPayerInvoices() {
  const { user } = useAuth();
  const [state, setState] = useState(null), [attempt, setAttempt] = useState(0);
  const scope = useSetupPageScope(user, activeBarn.get() || user?.barn_id, () => setState(null));
  const {capture,current,config,locked} = scope;
  useEffect(() => {
    const epoch = capture(); let mounted = true;
    if (locked) return undefined;
    api.get("/billing/trainer-invoices", config).then(({data}) => {
      if (!Array.isArray(data)) throw new Error();
      if (mounted && current(epoch)) setState({ rows: data.filter(row => row.owner_id === user?.id) });
    }).catch(() => { if (mounted && current(epoch)) setState({ error: true }); });
    return () => { mounted = false; };
  }, [capture,current,config,locked,attempt,user?.id]);
  if (locked) return null;
  if (!state) return <p role="status">Checking trainer invoices…</p>;
  if (state.error) return <p>Trainer invoices are unavailable. <button onClick={() => setAttempt(n=>n+1)}>Retry</button></p>;
  if (!state.rows.length) return null;
  return <section className="my-6"><h2 className="font-display text-2xl">Trainer invoices</h2><p>Invoices issued under your accepted training or lesson agreement.</p>{state.rows.map(row => <article key={row.id} className="border rounded p-4 my-3"><h3 className="break-all">Invoice {row.invoice_number || row.id}</h3><p>{row.service_from}–{row.service_through} · Due {row.due_date}</p><p>Original service amount: {row.currency} {Number(row.total).toFixed(2)} · {row.status}</p>{row.financial_projection?.collectable && Number.isSafeInteger(row.financial_projection?.quote?.buyer_price_cents) ? <p className="font-semibold" data-testid={`trainer-invoice-payable-${row.id}`}>Current price including the platform service fee: {row.currency} {(row.financial_projection.quote.buyer_price_cents/100).toFixed(2)}</p> : <p>{row.financial_projection?.collection_hold ? "Payment requires review before a payable price can be confirmed." : "No current payment due."}</p>}<p>Remaining service amount: {Number.isSafeInteger(row.financial_projection?.remaining_service_amount_cents) ? (row.financial_projection.remaining_service_amount_cents / 100).toFixed(2) : "Needs review"}</p>{row.financial_projection?.collection_hold && <p role="note">{row.financial_projection.collection_hold}</p>}<ul>{(row.items || []).map((item,index)=><li key={index}>{item.description} · {item.amount}</li>)}</ul><TrainerInvoicePayment invoice={row} scope={scope} /></article>)}</section>;
}


function TrainerInvoicePayment({invoice,scope}) {
  const [preview,setPreview]=useState(null),[rail,setRail]=useState("card"),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const gate=useRef(false);
  const read=async()=>{if(gate.current||scope.locked)return;gate.current=true;setBusy(true);setError("");const epoch=scope.capture();try{const {data}=await api.get(`/billing/trainer-invoices/${invoice.id}/payment-preview`,scope.config);if(scope.current(epoch))setPreview(data);}catch(failure){if(scope.current(epoch))setError(typeof failure?.response?.data?.detail==="string"?failure.response.data.detail:"Payment details are unavailable.");}finally{if(scope.current(epoch)){gate.current=false;setBusy(false);}}};
  const pay=async()=>{if(gate.current||scope.locked||!preview?.collectable)return;gate.current=true;setBusy(true);setError("");const epoch=scope.capture();try{const {data}=await api.post(`/billing/trainer-invoices/${invoice.id}/checkout`,{payment_rail:rail},scope.config);if(scope.current(epoch)&&data?.url)window.location.assign(data.url);}catch(failure){if(scope.current(epoch)){setPreview(null);setError(typeof failure?.response?.data?.detail==="string"?failure.response.data.detail:"Payment outcome is unconfirmed. Check the invoice before trying again.");}}finally{if(scope.current(epoch)){gate.current=false;setBusy(false);}}};
  if(scope.locked)return null;
  const quote=preview?.financial_projection?.quote;
  return <div className="mt-3">{error&&<p role="alert">{error}</p>}<button className="btn-secondary" disabled={busy} onClick={read}>Review payment</button>{preview&&<><p>{preview.collection_hold}</p>{preview.collectable&&quote&&<><label>Payment method<select value={rail} disabled={busy} onChange={event=>setRail(event.target.value)}>{(preview.payment_options?.rails||[]).map(option=><option key={option.rail} value={option.rail}>{option.label}</option>)}</select></label><p>Price including the platform service fee: ${((rail==="bank_transfer"?quote.ach_price_cents:quote.buyer_price_cents)/100).toFixed(2)}</p>{rail==="bank_transfer"&&<p>Bank transfers remain pending until settlement. A returned transfer carries the disclosed $25 fee.</p>}<button className="btn-primary" disabled={busy} onClick={pay}>Continue to secure payment</button></>}</>}</div>;
}
