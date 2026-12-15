import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { api } from "../lib/api";
import ReceiptIntakeReview from "./ReceiptIntakeReview";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
test("review shows both source references, can cancel, and sends the displayed choice only on confirmation", async () => {
  const choice = { barn_id: "barn-a", candidate_type: "invoice", destination_id: "draft_extraction", version: "abc", manual_source_id: "manual-1" };
  api.get.mockResolvedValue({ data: { choice, barn_name: "Synthetic Hay Barn", comparison: "exact_bytes",
    sources: [{ id: "gmail-1", origin: "gmail" }, { id: "manual-1", origin: "manual" }] } });
  api.post.mockResolvedValue({ data: choice }); const confirmed = jest.fn();
  render(<ReceiptIntakeReview sourceId="gmail-1" sourceType="invoice" onConfirmed={confirmed} />);
  fireEvent.click(screen.getByText("Review receipt destination"));
  expect(await screen.findByText(/identical content/)).toBeVisible();
  for (const label of [/Synthetic Hay Barn/, /Gmail attachment · gmail-1/, /Manual upload · manual-1/, /Private AI drafts/, /Supplier invoice or receipt/])
    expect(screen.getByText(label)).toBeVisible();
  fireEvent.click(screen.getByText("Cancel receipt review")); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Review receipt destination")); fireEvent.click(await screen.findByText("Confirm receipt destination"));
  await waitFor(() => expect(confirmed).toHaveBeenCalledWith(choice));
  expect(api.post.mock.calls).toEqual([["/ai/receipt-intake/gmail-1/confirm",choice]]);
});

test("a chosen lookalike is compared again after cancellation without another upload", async () => {
  const manualId = "ai_src_lookalike";
  const base = { barn_name: "Synthetic Barn", choice: { barn_id: "barn-a", candidate_type: "invoice" },
    sources: [{ id: "mail", origin: "gmail" }] };
  api.get.mockReset().mockImplementation(async (_, { params }) => ({ data: params.manual_source_id
    ? { ...base, sources: [...base.sources, { id: manualId, origin: "manual" }], comparison: "different_bytes" }
    : { ...base, comparison: "no_match" } }));
  api.post.mockReset().mockResolvedValueOnce({ data: { source: { id: manualId },
    upload: { url: "/synthetic-store", headers: { "Content-Type": "application/pdf" } } } }).mockResolvedValueOnce({});
  const hash = jest.spyOn(require("../lib/uploads"), "sha256Hex").mockResolvedValue("f".repeat(64));
  const priorFetch = global.fetch; global.fetch = jest.fn().mockResolvedValue({ ok: true });
  try {
    function ReviewWithParentSelection() {
      const [selected, setSelected] = React.useState(null);
      return <ReceiptIntakeReview sourceId="mail" sourceType="invoice" manualSourceId={selected}
        onManualSelected={setSelected} onConfirmed={jest.fn()} />;
    }
    render(<ReviewWithParentSelection />);
    fireEvent.click(screen.getByText("Review receipt destination"));
    const file = new File(["synthetic PDF fixture"], "similar.pdf", { type: "application/pdf" });
    fireEvent.change(await screen.findByLabelText("Compare a manual PDF"), { target: { files: [file] } });
    expect(await screen.findByText(/different content/)).toBeVisible();
    fireEvent.click(screen.getByText("Cancel receipt review"));
    fireEvent.click(screen.getByText("Review receipt destination"));
    expect(await screen.findByText(/different content/)).toBeVisible();
    expect(api.get.mock.calls.map(([, {params}]) => params.manual_source_id)).toEqual([undefined, manualId, manualId]);
    expect(api.post).toHaveBeenCalledTimes(2);
  } finally { hash.mockRestore(); global.fetch = priorFetch; }
});

test.each([["mail", "manual-b"], ["another-mail", "manual-a"]])(
  "a changed input invalidates its pending comparison without refetching: %s, %s", async (sourceId, manualSourceId) => {
    let finishOldRead;
    const proposal = (barn, mail, manual) => ({ data: {
      barn_name: barn, choice: { barn_id: barn, candidate_type: "invoice" }, comparison: "different_bytes",
      sources: [{ origin: "gmail", id: mail }, { origin: "manual", id: manual }],
    } });
    api.get.mockReset().mockImplementationOnce(() => new Promise(resolve => { finishOldRead = resolve; }))
      .mockResolvedValueOnce(proposal("Current barn", sourceId, manualSourceId));
    const page = render(<ReceiptIntakeReview sourceId="mail" sourceType="invoice" manualSourceId="manual-a" />);
    fireEvent.click(screen.getByText("Review receipt destination"));
    page.rerender(<ReceiptIntakeReview sourceId={sourceId} sourceType="invoice" manualSourceId={manualSourceId} />);
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Review receipt destination")).toBeEnabled();
    fireEvent.click(screen.getByText("Review receipt destination"));
    expect(await screen.findByText(/Current barn/)).toBeVisible();
    await act(async () => { finishOldRead(proposal("Old barn", "mail", "manual-a")); });
    expect(screen.queryByText(/Old barn/)).toBeNull();
    expect(screen.getByText(/Current barn/)).toBeVisible();
    expect(api.get.mock.calls).toEqual([
      ["/ai/receipt-intake/mail", { params: { manual_source_id: "manual-a" } }],
      [`/ai/receipt-intake/${sourceId}`, { params: { manual_source_id: manualSourceId } }],
    ]);
  });
