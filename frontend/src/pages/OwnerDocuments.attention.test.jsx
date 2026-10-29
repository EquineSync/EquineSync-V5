// FF-30-R010/R007: provider attention and an automatic email reply show beside
// the status, which they do not change.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Waiver ${id}`, document_type: "general_liability_waiver",
  status: "sent", required_signer_count: 0, signed_count: 0, ...extra });

test("attention and an automatic reply are shown without changing the status", async () => {
  api.get.mockResolvedValue({ data: { documents: [doc("a", { provider_attention: true, delivery_state: "autoresponded" }), doc("b")] } });
  render(<MemoryRouter><OwnerDocuments /></MemoryRouter>);
  const flagged = await screen.findByTestId("owner-document-card-a");
  expect(flagged).toHaveTextContent("sent");
  expect(flagged).toHaveTextContent("Needs attention");
  expect(flagged).toHaveTextContent("An automatic reply came back; the email may not have been delivered.");
  const plain = screen.getByTestId("owner-document-card-b");
  expect(plain).not.toHaveTextContent("Needs attention");
  expect(plain).not.toHaveTextContent("automatic reply");
});
