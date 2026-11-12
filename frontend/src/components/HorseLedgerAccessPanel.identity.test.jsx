// Providers 5c (founder 20d and 20g): with provider_identity_shown on, the server marks owner identity as not hideable
// from providers and sends its rule. The form leaves that box out for a provider, says why, and never sends a box
// ticked under another category. With the switch off (every key hideable, no rule) the form is as before.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: jest.fn(), disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

const RULE = "A provider with access to a horse sees who owns it, so owner identity can't be hidden from them.";

function serve(switchOn) {
  api.get.mockImplementation(() => Promise.resolve({ data: {
    items: [], viewer_role: "owner", owner_controls: true, listing: "for_sale", no_hide_rule: "No hiding care.",
    categories: [{ key: "provider", label: "Provider", allowed_now: true, grantee_roles: ["veterinarian"] },
                 { key: "prospective_buyer", label: "Prospective buyer", allowed_now: true, grantee_roles: ["horse_owner"] }],
    redactions: [{ key: "owner_identity", label: "Owner identity", hideable_from_providers: !switchOn },
                 { key: "emergency_contacts", label: "Emergency contacts", hideable_from_providers: true }],
    provider_identity_rule: switchOn ? RULE : null,
  } }));
}

beforeEach(() => {
  api.post.mockReset().mockResolvedValue({ data: { projection_version: "lpv1:x", redactions: [], limitations: [] } });
});

async function open() {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
}

test("with the switch on, a provider grant offers no owner-identity box and says why", async () => {
  serve(true);
  await open();
  expect(screen.queryByTestId("ledger-grant-redact-owner_identity")).toBeNull();
  expect(screen.getByTestId("ledger-grant-redact-emergency_contacts")).toBeInTheDocument();
  expect(screen.getByTestId("ledger-provider-identity-rule")).toHaveTextContent("owner identity can't be hidden");
});

test("a box ticked for another category is never sent for a provider", async () => {
  serve(true);
  await open();
  await userEvent.selectOptions(screen.getByTestId("ledger-grant-category"), "prospective_buyer");
  expect(screen.queryByTestId("ledger-provider-identity-rule")).toBeNull();
  await userEvent.click(screen.getByTestId("ledger-grant-redact-owner_identity"));
  await userEvent.click(screen.getByTestId("ledger-grant-redact-emergency_contacts"));
  await userEvent.selectOptions(screen.getByTestId("ledger-grant-category"), "provider");
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), "Spring vaccines");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  expect(api.post).toHaveBeenCalledWith("/horses/h1/ledger-access/review",
    expect.objectContaining({ category: "provider", redactions: ["emergency_contacts"] }), {});
});

test("with the switch off, the owner-identity box is offered for a provider as before", async () => {
  serve(false);
  await open();
  expect(screen.getByTestId("ledger-grant-redact-owner_identity")).toBeInTheDocument();
  expect(screen.queryByTestId("ledger-provider-identity-rule")).toBeNull();
});
