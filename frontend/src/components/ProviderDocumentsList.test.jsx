// FD-2026-09-09-28: the owner's read-only list of provider reports.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s, activeBarn:{get:()=>"barn"} }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"owner",barn_id:"barn"}})}));
import { api } from "../lib/api";
import ProviderDocumentsList from "./ProviderDocumentsList";

test("lists the reports with the viewer the API named and no remove action", async () => {
  api.get.mockResolvedValue({ data: { viewer: "owner", items: [{ id: "pdoc_1", kind: "farrier_report", title: "Trim notes", provider_name: "Sam Farrier", uploaded_at: "2026-09-22" }] } });
  render(<ProviderDocumentsList horseId="h1" />);
  expect(await screen.findByTestId("provider-documents-list-row-pdoc_1")).toHaveTextContent("Farrier report");
  expect(screen.getByTestId("provider-documents-list")).toHaveAttribute("data-viewer", "owner");
  expect(screen.getByTestId("provider-documents-list-open-pdoc_1")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /remove/i })).toBeNull();
});

test("renders nothing when there are no reports or the viewer may not see the horse", async () => {
  api.get.mockResolvedValueOnce({ data: { viewer: "facility", items: [] } });
  const { container, unmount } = render(<ProviderDocumentsList horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="provider-documents-list"]')).toBeNull();
  unmount();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  const { container: c2 } = render(<ProviderDocumentsList horseId="h2" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(c2.querySelector('[data-testid="provider-documents-list"]')).toBeNull();
});
