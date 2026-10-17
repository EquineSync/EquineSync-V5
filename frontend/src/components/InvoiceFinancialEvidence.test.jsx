import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import InvoiceFinancialEvidence from "./InvoiceFinancialEvidence";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
const proof = { available: true, actor: { id: "historic-actor", role: "trainer" }, amount_cents: 100, currency: "USD", source: { reviewed_base_version: "base-before", record_version: "record-before" }, times: { source_at: 1790812800, effective_at: "2026-10-01", recorded_at: "2026-10-02T10:00:00Z" }, authority: { barn_id: "barn", owner_id: "payer" }, links: {}, missing: [] };
const record = { invoice_id: "invoice", evidence_version: "invoice-evidence-v1", historical_notice: "Missing history was not reconstructed.", allocations: [{ id: "entry", kind: "external_payment", amount_cents: 100, currency: "USD", evidence: proof }], commands: [], registered_commands: [], sends: [], provider_events: [], audit_events: [], first_view: { available: false }, latest_processor_outcome: { available: false } };
const capture = () => () => true;
const base = { invoiceId: "invoice", contextKey: "manager:barn", capture, requestConfig: { _expectedUser: "manager", _expectedBarn: "barn" } };
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: record }); });

test("loads only on explicit action and distinguishes source, receipt and historical attribution", async () => {
 render(<InvoiceFinancialEvidence {...base} />);
 expect(api.get).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button", { name: "Load invoice evidence" }));
 expect(await screen.findByText(/Role at action: trainer/)).toHaveTextContent("1.00 USD");
 expect(api.get).toHaveBeenCalledWith("/invoices/invoice/financial-evidence", base.requestConfig);
 expect(screen.getByText(/Source time:/)).toHaveTextContent("2026-10-01T00:00:00.000Z");
 expect(screen.getByText(/Source time:/)).toHaveTextContent("Recorded: 2026-10-02T10:00:00Z");
 expect(screen.getAllByText(/Historical authority or source details were not recorded/)).toHaveLength(3);
 expect(screen.getByText("base-before")).toBeInTheDocument();
});

test.each([401,403,404])("access rejection %i removes previously displayed private evidence", async status => {
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 await screen.findByText(/Role at action: trainer/);
 api.get.mockRejectedValueOnce({ response: { status } });fireEvent.click(screen.getByText("Load invoice evidence"));
 await screen.findByRole("status");expect(screen.queryByText(/Role at action: trainer/)).not.toBeInTheDocument();
 expect(screen.getByText("Download audit evidence")).toBeDisabled();
});

test.each(["context", "invoice", "lock", "close", "unmount"])("%s change fences a late private response", async change => {
 const pending=deferred();api.get.mockReturnValueOnce(pending.promise);
 const view=render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 if(change==="context") view.rerender(<InvoiceFinancialEvidence {...base} contextKey="other:barn" />);
 if(change==="invoice") view.rerender(<InvoiceFinancialEvidence {...base} invoiceId="other" />);
 if(change==="lock") view.rerender(<InvoiceFinancialEvidence {...base} locked />);
 if(change==="close") fireEvent.click(screen.getByText("Close evidence"));
 if(change==="unmount") view.unmount();
 await act(async()=>pending.resolve({data:record}));
 expect(screen.queryByText(/Role at action: trainer/)).not.toBeInTheDocument();
});

test("download rechecks current access and revokes its short-lived object URL", async () => {
 const make=jest.fn(()=>"blob:synthetic"),revoke=jest.fn(),click=jest.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
 URL.createObjectURL=make;URL.revokeObjectURL=revoke;
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));await screen.findByText(/Role at action: trainer/);
 fireEvent.click(screen.getByText("Download audit evidence"));await screen.findByText(/Role at action: trainer/);
 expect(api.get).toHaveBeenCalledTimes(2);expect(make).toHaveBeenCalledWith(expect.any(Blob));expect(click).toHaveBeenCalledTimes(1);expect(revoke).toHaveBeenCalledWith("blob:synthetic");click.mockRestore();
});

test("wrong invoice or schema is refused instead of exposing returned evidence", async () => {
 api.get.mockResolvedValue({data:{...record,invoice_id:"other"}});render(<InvoiceFinancialEvidence {...base} />);
 fireEvent.click(screen.getByText("Load invoice evidence"));await screen.findByRole("status");expect(screen.queryByText(/Role at action: trainer/)).not.toBeInTheDocument();
});

test("provider original integrity remains distinct from a changed later delivery", async () => {
 api.get.mockResolvedValue({data:{...record,provider_events:[{id:"event",type:"checkout.session.completed",processing_status:"ok",object_id:"session",first_delivery:{authenticity:"signature_verified",source_created:1790812800,received_at:"2026-10-02T10:00:00Z",raw_sha256:"original-digest"},last_delivery_matches_first:false}]}});
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 expect(await screen.findByText(/Latest delivery content differs/)).toBeInTheDocument();
 expect(screen.getByText(/Verification:/)).toHaveTextContent("signature verified");expect(screen.getByText("original-digest")).toBeInTheDocument();
});


test("original creation and refund portions retain their distinct evidence", async () => {
 api.get.mockResolvedValue({data:{...record,creation:{...proof,record:{status:"draft",invoice_number:"INV-0007"},amount_cents:2500},allocations:[{id:"refund",kind:"processor_refund",amount_cents:1250,charged_refund_cents:1350,fee_refund_cents:100,currency:"USD",evidence:{...proof,amount_cents:1250}}]}});
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 expect(await screen.findByText(/Invoice state at action:/)).toHaveTextContent("draft · INV-0007");
 expect(screen.getByText(/Payer refund:/)).toHaveTextContent("13.50 USD · Fee portion: 1.00 USD");
 expect(screen.getByRole("heading",{name:"Original invoice creation"})).toBeInTheDocument();
});

test("verified provider-originated outcome does not invent a missing human role", async () => {
 api.get.mockResolvedValue({data:{...record,allocations:[],latest_processor_outcome:{...proof,actor:{},provider:{authenticity:"signature_verified"},times:{source_at:1e100,recorded_at:"2026-10-02"}}}});
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 expect(await screen.findByText(/Attribution: Provider event or response/)).toBeInTheDocument();
 expect(screen.queryByText(/Role at action: Not recorded/)).not.toBeInTheDocument();
 expect(screen.getByText(/Source time:/)).toHaveTextContent("Source time: Not recorded");
});


test("an empty provider projection cannot be labeled as a provider action", async () => {
 api.get.mockResolvedValue({data:{...record,allocations:[],creation:{...proof,actor:{},provider:{}}}});
 render(<InvoiceFinancialEvidence {...base} />);fireEvent.click(screen.getByText("Load invoice evidence"));
 expect(await screen.findByText(/Role at action: Not recorded/)).toBeInTheDocument();
 expect(screen.queryByText(/Attribution: Provider event or response/)).not.toBeInTheDocument();
});
