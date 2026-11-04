// FF-10-R007 slice 3: the barn's documents waiting for review; nothing where the read is refused or the lane is off.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => String(s).slice(0, 10) }));
import { api } from "../lib/api";
import DocumentReviewQueue from "./DocumentReviewQueue";

const row = { id: "d1", horse_id: "h 1", horse_name: "Comet", title: "Coggins 2026", kind_label: "Coggins / EIA", issued_at: "2026-10-01",
  expires_at: "2027-10-01", uploaded_by_name: "Ada", uploaded_at: "2026-11-01T09:00:00Z" };
const view = () => render(<MemoryRouter><DocumentReviewQueue /></MemoryRouter>);

test.each([404, 403])("a %s shows nothing", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = view();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/documents/review-queue"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("an empty queue shows nothing", async () => {
  api.get.mockResolvedValue({ data: { items: [], count: 0, truncated: false } });
  const { container } = view();
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
});

test("each document shows its dates and links to its horse's documents", async () => {
  api.get.mockResolvedValue({ data: { count: 2, truncated: false, items: [row,
    { ...row, id: "d2", issued_at: null, expires_at: null, expiry: "unknown", title: "", horse_name: "" }] } });
  view();
  const first = await screen.findByTestId("document-review-d1");
  expect(first).toHaveTextContent("Coggins 2026 · Comet");
  expect(first).toHaveTextContent("Issued 2026-10-01 · expires 2027-10-01");
  expect(first).toHaveTextContent("Added by Ada on 2026-11-01");
  expect(screen.getByTestId("document-review-open-d1")).toHaveAttribute("href", "/horses/h%201?tab=care#staff-horse-documents");
  expect(screen.getByRole("link", { name: "Review Coggins 2026 for Comet" })).toBeInTheDocument();
  expect(screen.getByTestId("document-review-d2")).toHaveTextContent("Issue date not given · expiry unknown");
  expect(screen.queryByTestId("document-review-more")).not.toBeInTheDocument();
});

test("a long queue says only the oldest are shown, with the full count", async () => {
  api.get.mockResolvedValue({ data: { items: [row], count: 250, truncated: true } });
  view();
  expect(await screen.findByTestId("document-review-queue")).toHaveTextContent("Documents to review (250)");
  expect(screen.getByTestId("document-review-more")).toHaveTextContent("The oldest 1 are shown.");
});
