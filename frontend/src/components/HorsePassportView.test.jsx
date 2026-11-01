// FF-06-R004: the passport card shows each field as known or unknown, marks a
// disputed one with its reason, and hides itself when the read is refused.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import HorsePassportView from "./HorsePassportView";

const field = (over) => ({ value: null, state: "unknown", source: "profile", as_of: null, disputed: false, disputed_reason: null, ...over });

test("fields read as value or unknown, with source and disputes", async () => {
  api.get.mockResolvedValue({ data: {
    purpose: "owner_view", generated_at: "2026-11-01T07:00:00Z", notice: "Editing them does not transfer ownership.",
    fields: {
      name: field({ value: "Bella", state: "known", disputed: true, disputed_reason: "Another horse in this barn has the same name." }),
      breed: field({ value: "Hanoverian", state: "known", source: "correction", as_of: "2026-10-05" }),
      color: field(),
    },
    passport_recorded: true, passport_record: { passport_number: "P-77", issued_by: "BHS" },
    life: { available: true, life_status: "retired", meaning: null },
  } });
  render(<HorsePassportView horseId="h1" />);
  expect(await screen.findByTestId("horse-passport-view")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/passport", { params: { purpose: "owner_view" } });
  expect(screen.getByTestId("horse-passport-field-color")).toHaveTextContent("Unknown");
  expect(screen.getByTestId("horse-passport-field-breed")).toHaveTextContent("Corrected 2026-10-05");
  expect(screen.getByTestId("horse-passport-dispute-name")).toHaveTextContent("same name");
  expect(screen.getByTestId("horse-passport-record")).toHaveTextContent("Passport P-77, issued by BHS");
  expect(screen.getByTestId("horse-passport-life")).toHaveTextContent("Retired");
  expect(screen.getByTestId("horse-passport-notice")).toHaveTextContent("does not transfer ownership");
});

test("a refused or switched-off read shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<HorsePassportView horseId="h1" purpose="grant_review" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("a grantee's view has no passport record line and undated profile values say so", async () => {
  api.get.mockResolvedValue({ data: { purpose: "grant_review", generated_at: "2026-11-01", notice: "n",
    fields: { name: field({ value: "Bella", state: "known" }) } } });
  render(<HorsePassportView horseId="h1" purpose="grant_review" />);
  expect(await screen.findByTestId("horse-passport-field-name")).toHaveTextContent("Profile (date not recorded)");
  expect(screen.queryByTestId("horse-passport-record")).toBeNull();
  expect(screen.queryByTestId("horse-passport-life")).toBeNull();
});
