import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { invoiceMoney } from "../lib/invoiceFinancialProjection";

export function InvoiceTaxDetails({ details }) {
  if (!details) return <p>Tax details were not recorded</p>;
  const rows = [
    ["Jurisdiction", details.jurisdiction_label], ["Jurisdiction code", details.jurisdiction_code],
    ["Category", details.category_label], ["Category code", details.category_code],
    ["Treatment", { taxable: "Taxable", zero: "Configured zero", exempt: "Documented exemption" }[details.treatment]],
    ...(details.exemption_label ? [["Exemption", details.exemption_label]] : []),
    ["Taxable base", invoiceMoney(details.taxable_base_cents)], ["Tax rate", `${details.rate_basis_points / 100}%`],
    ["Tax", invoiceMoney(details.tax_cents)], ["Total", invoiceMoney(details.total_cents)], ["Currency", details.currency],
  ];
  return <dl aria-label="Invoice tax details" className="my-3 space-y-1 text-sm">
    {rows.map(([label, value]) => <div key={label} className="flex gap-4"><dt>{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}

const path = "/billing/facility-tax-source";
const fields = [
  ["jurisdiction_code", "Jurisdiction code"], ["jurisdiction_label", "Jurisdiction name"],
  ["category_code", "Category code"], ["category_label", "Category name"],
  ["effective_from", "Effective from", "date"], ["effective_through", "Effective through", "date"],
];

export function FacilityTaxSettings({ barnId, newRequestId }) {
  const [current, setCurrent] = useState(undefined);
  const [published, setPublished] = useState(null);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({});
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const attempt = useRef(null);
  useEffect(() => {
    let active = true;
    async function read() {
      try {
        const { data } = await api.get(path);
        if (!active) return;
        if (data !== null && (data?.barn_id !== barnId || !Number.isInteger(data.version))) {
          setCurrent(undefined);
          setMessage("Current tax version unavailable.");
          return;
        }
        setCurrent(data);
        setMessage("");
        setForm(data ? { ...data, rate: String(data.rate_basis_points / 100) } : {});
      } catch (error) {
        if (!active) return;
        setCurrent(undefined);
        if ([403, 404].includes(error.response?.status)) {
          setPublished(null); setOpen(false); setForm({}); setMessage("");
        } else {
          setMessage("Current tax version unavailable.");
        }
      }
    }
    read();
    return () => { active = false; };
  }, [refresh, barnId]);
  const change = (key, value) => {
    setMessage("");
    setForm(previous => ({ ...previous, [key]: value }));
  };
  const publish = async event => {
    event.preventDefault();
    if (busy || current === undefined) return;
    const command = attempt.current || {
      ...Object.fromEntries(fields.map(([key]) => [key, form[key]])),
      expected_barn_id: barnId, expected_version: current?.version ?? null, request_id: newRequestId(),
      treatment: form.treatment, currency: "USD",
      rate_basis_points: form.treatment === "taxable" ? Math.round(Number(form.rate) * 100) : 0,
      ...(form.treatment === "exempt" ? { exemption_label: form.exemption_label, exemption_reference: form.exemption_reference } : {}),
    };
    attempt.current = command;
    setBusy(true);
    try {
      const { data } = await api.post(path, command);
      if (data?.barn_id !== barnId || !Number.isInteger(data.version)) throw Error("Publication unconfirmed");
      attempt.current = null;
      setPublished(data.version);
      setCurrent(undefined); setForm({}); setMessage(""); setRefresh(n => n + 1);
    } catch (error) {
      if ([403, 404].includes(error.response?.status)) {
        setCurrent(undefined); setPublished(null); setOpen(false); setForm({}); setMessage(""); attempt.current = null;
      } else if ([409, 422].includes(error.response?.status)) {
        setMessage("The version or its settings need review. Reload the current version before publishing.");
        attempt.current = null;
      } else {
        setMessage("Publication is unconfirmed. Retry the same publication to check its result.");
      }
    } finally { setBusy(false); }
  };
  if (current === undefined && !message && !published) return null;
  const reload = () => { setCurrent(undefined); setMessage(""); setRefresh(n => n + 1); };
  return <div className="my-4">
    {current !== undefined && <button type="button" className="btn-secondary" aria-expanded={open} onClick={() => setOpen(!open)}>Facility tax settings</button>}
    {(open || current === undefined) && <section aria-label="Facility tax settings">
      {published && <p role="status">Published version {published}</p>}
      {current === undefined ? <>
        <p role="status">{message || "Checking current tax settings…"}</p>
        {message && <button type="button" onClick={reload}>Retry current tax settings</button>}
      </> : <>
        <p>{current ? `Current version ${current.version}` : "No current tax version"}</p>
        <form onSubmit={publish}>
          <fieldset disabled={busy || Boolean(attempt.current)} className="grid gap-2 md:grid-cols-2">
            {fields.map(([key, label, type]) => <label key={key}>{label}
              <input className="input" type={type || "text"} required value={form[key] || ""}
                onChange={e => change(key, e.target.value)} /></label>)}
            <label>Tax treatment<select required value={form.treatment || ""} onChange={e => change("treatment", e.target.value)}>
              <option value="">Select treatment</option><option value="taxable">Taxable</option>
              <option value="zero">Configured zero</option><option value="exempt">Documented exemption</option>
            </select></label>
            <label>Tax rate (%)<input type="number" min="0.01" step="0.01" required={form.treatment === "taxable"}
              disabled={["zero", "exempt"].includes(form.treatment)} value={["zero", "exempt"].includes(form.treatment) ? "0" : form.rate || ""}
              onChange={e => change("rate", e.target.value)} /></label>
            {form.treatment === "exempt" && <>
              <label>Restricted evidence reference<input required value={form.exemption_reference || ""} onChange={e => change("exemption_reference", e.target.value)} /></label>
              <label>Invoice exemption label<input required value={form.exemption_label || ""} onChange={e => change("exemption_label", e.target.value)} /></label>
            </>}
          </fieldset>
          {message && <p role="status">{message} {!attempt.current && <button type="button" onClick={reload}>Reload version</button>}</p>}
          <button className="btn-primary" type="submit" disabled={busy}>Publish tax version</button>
        </form>
      </>}
    </section>}
  </div>;
}
