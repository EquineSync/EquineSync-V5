// FD-2026-09-27-37: the trainer enters what they receive and sees the
// buyer-facing Package Price as they type; the API gets proceeds in cents.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { toast } from "sonner";
import { api } from "../lib/api";
import TrainerPackagesPanel from "./TrainerPackagesPanel";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "trainer" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),guardLeave:action=>action()}) }));


const legacyPkg = { id: "tpkg_old", name: "Consult", price: 3.0, trainer_proceeds_cents: 100, platform_service_fee_cents: 200, package_price_cents: 300, lesson_credits: 1, active: true };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
});

test("typing what the trainer receives previews the fee and the buyer price, and submits cents", async () => {
  api.post.mockImplementation((url,body)=>Promise.resolve({data:{request_id:body.request_id,adapter:"trainer_package",action:"create",state:"completed",result:{id:"package-new"}}}));
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-name"), "Ten lessons");
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "150");
  await userEvent.type(screen.getByTestId("trainer-package-credits"), "10");

  expect(screen.getByTestId("trainer-package-preview-proceeds")).toHaveTextContent("$150.00");
  expect(screen.getByTestId("trainer-package-preview-fee")).toHaveTextContent("$10.50");
  expect(screen.getByTestId("trainer-package-preview-price")).toHaveTextContent("$160.50");

  await userEvent.click(screen.getByTestId("trainer-package-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/trainer_package/create", expect.objectContaining({data:{payload:{
    name: "Ten lessons", description: null, trainer_proceeds_cents: 15000, lesson_credits: 10,
  }}}),expect.objectContaining({_expectedUser:"author",_expectedBarn:"barn"})));
});

test("the fee rounds up to the cent in the preview, with the $2.00 minimum below about $28.57", async () => {
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "10.01");
  expect(screen.getByTestId("trainer-package-preview-fee")).toHaveTextContent("$2.00");
  expect(screen.getByTestId("trainer-package-preview-price")).toHaveTextContent("$12.01");
  await userEvent.clear(screen.getByTestId("trainer-package-proceeds"));
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "28.58");
  expect(screen.getByTestId("trainer-package-preview-fee")).toHaveTextContent("$2.01");
});

test("below the ten dollar floor nothing is sent", async () => {
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-name"), "Tiny");
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "9.99");
  await userEvent.type(screen.getByTestId("trainer-package-credits"), "1");
  await userEvent.click(screen.getByTestId("trainer-package-submit"));
  expect(api.post).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("$10.00"));
});

test("the list shows the buyer price and what the trainer receives", async () => {
  render(<TrainerPackagesPanel />);
  expect(await screen.findByTestId("trainer-package-price-tpkg_old")).toHaveTextContent("$3.00");
  expect(screen.getByTestId("trainer-package-proceeds-tpkg_old")).toHaveTextContent("you receive $1.00");
});

test("the refund sheet shows the buyer's refund and the fee disclosure before the trainer commits", async () => {
  const sale = { id: "tpp_1", package_name: "Ten lessons", price: 160.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 7, stripe_payment_intent_id: "pi_1" };
  api.get.mockImplementation((url, cfg) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
    if (url === "/trainer/package-purchases") return Promise.resolve({ data: [sale] });
    if (url === "/trainer/package-purchases/tpp_1/refund-preview") {
      const n = cfg?.params?.lesson_credits;
      return Promise.resolve({ data: { refund_cents: n * 1500, proceeds_refunded_cents: n * 1500, fee_retained_cents: 1050,
        disclosure: `Refund of $${(n * 15).toFixed(2)} for Ten lessons (${n} lesson credits). The EquineSync platform service fee of $10.50 is retained because a lesson credit was used.` } });
    }
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation((url,body)=>Promise.resolve({data:{request_id:body.request_id,adapter:"trainer_package_refund",action:"refund",state:"completed",result:{id:"tpp_1"}}}));
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-refund-tpp_1"));
  const preview = await screen.findByTestId("trainer-package-refund-preview-tpp_1");
  expect(preview).toHaveTextContent("Buyer receives $105.00");
  expect(preview).toHaveTextContent("$10.50 is retained because a lesson credit was used");

  await userEvent.clear(screen.getByTestId("trainer-package-refund-credits-tpp_1"));
  await userEvent.type(screen.getByTestId("trainer-package-refund-credits-tpp_1"), "2");
  await waitFor(() => expect(screen.getByTestId("trainer-package-refund-preview-tpp_1")).toHaveTextContent("Buyer receives $30.00"));

  await userEvent.type(screen.getByTestId("trainer-package-refund-reason-tpp_1"), "Rider injured");
  await userEvent.click(screen.getByTestId("trainer-package-refund-submit-tpp_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/trainer_package_refund/refund", expect.objectContaining({data:{target_id:"tpp_1",payload:{lesson_credits:2,reason:"Rider injured"}}}),expect.objectContaining({_expectedUser:"author",_expectedBarn:"barn"})));
});

test("no refund control on a depleted or pending purchase", async () => {
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
    if (url === "/trainer/package-purchases") return Promise.resolve({ data: [
      { id: "tpp_d", package_name: "Consult", price: 1, status: "depleted", lesson_credits_total: 1, lesson_credits_remaining: 0, stripe_payment_intent_id: "pi_d" },
      { id: "tpp_p", package_name: "Consult", price: 1.07, status: "pending", lesson_credits_total: 1, lesson_credits_remaining: 0 },
      { id: "tpp_r", package_name: "Consult", price: 1.07, status: "refunded", lesson_credits_total: 1, lesson_credits_remaining: 0, refunded_amount_cents: 107, platform_fee_retained_cents: 0 },
    ] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesPanel />);
  await screen.findByTestId("trainer-package-sale-tpp_d");
  expect(screen.queryByTestId("trainer-package-refund-tpp_d")).toBeNull();
  expect(screen.queryByTestId("trainer-package-refund-tpp_p")).toBeNull();
  expect(screen.getByTestId("trainer-package-sale-refunded-tpp_r")).toHaveTextContent("Refunded $1.07");
});

describe("credit expiry terms (FF-14-R006)", () => {
  const withOptions = (available) => api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg, { ...legacyPkg, id: "tpkg_exp", credit_expiry: { expires: true, expires_after_days: 30, at_expiry: "forfeit", refund_form: null, terms_version: 1 } }] });
    if (url === "/trainer/packages/terms-options") return Promise.resolve({ data: { credit_expiry: { available, max_days: 1095, at_expiry: ["forfeit", "refund"], refund_forms: ["account_credit", "cash"] } } });
    return Promise.resolve({ data: [] });
  });
  const fill = async () => {
    await userEvent.click(await screen.findByTestId("trainer-package-new"));
    await userEvent.type(screen.getByTestId("trainer-package-name"), "Ten lessons");
    await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "150");
    await userEvent.type(screen.getByTestId("trainer-package-credits"), "10");
  };
  const sent = () => api.post.mock.calls.find(([url]) => url === "/editor-commands/trainer_package/create")?.[1]?.data?.payload;
  beforeEach(() => api.post.mockImplementation((url,body)=>Promise.resolve({data:{request_id:body.request_id,adapter:"trainer_package",action:"create",state:"completed",result:{id:"package-new"}}})));

  test("while the API does not allow expiry, the form offers none and sends none", async () => {
    withOptions(false);
    render(<TrainerPackagesPanel />);
    await fill();
    expect(screen.queryByTestId("trainer-package-expiry")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("trainer-package-submit"));
    await waitFor(() => expect(sent()).toEqual({ name: "Ten lessons", description: null, trainer_proceeds_cents: 15000, lesson_credits: 10 }));
  });

  test("with expiry offered but unticked, the payload is exactly as before", async () => {
    withOptions(true);
    render(<TrainerPackagesPanel />);
    await fill();
    expect(await screen.findByTestId("trainer-package-expires")).not.toBeChecked();
    await userEvent.click(screen.getByTestId("trainer-package-submit"));
    await waitFor(() => expect(sent()).toEqual({ name: "Ten lessons", description: null, trainer_proceeds_cents: 15000, lesson_credits: 10 }));
  });

  test("an expired sale with refund terms says the refund is not handled yet", async () => {
    const sale = { id: "tpp_r", package_name: "Ten lessons", price: 160.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 3,
      activated_at: "2025-01-01T12:00:00+00:00", credit_expiry: { expires: true, expires_after_days: 30, at_expiry: "refund", refund_form: "cash" },
      credit_expires_at: "2025-01-31T12:00:00+00:00" };
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: [sale] });
      return Promise.resolve({ data: [] });
    });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-expiry-tpp_r")).toHaveTextContent(/Refund due as cash: not handled yet\.$/);
  });

  test("no refund is shown as due when the expiry is unreadable or nothing is left", async () => {
    const base = { package_name: "Ten lessons", price: 160.5, status: "active", lesson_credits_total: 10, activated_at: "2025-01-01T12:00:00+00:00",
      credit_expiry: { expires: true, expires_after_days: 30, at_expiry: "refund", refund_form: "cash" } };
    const sales = [{ ...base, id: "tpp_u", lesson_credits_remaining: 3, credit_expiry_unreadable: true },
                   { ...base, id: "tpp_0", lesson_credits_remaining: 0, status: "depleted", credit_expires_at: "2025-01-31T12:00:00+00:00" }];
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: sales });
      return Promise.resolve({ data: [] });
    });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-expiry-tpp_u")).toHaveTextContent(/needs review/);
    expect(screen.getByTestId("trainer-package-sale-expiry-tpp_u")).not.toHaveTextContent(/Refund due/);
    expect(screen.getByTestId("trainer-package-sale-expiry-tpp_0")).not.toHaveTextContent(/Refund due/);
  });

  test("unticked sends no terms; ticked defaults to forfeit; a refund needs its form", async () => {
    withOptions(true);
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-terms-tpkg_exp")).toHaveTextContent("Credits expire 30 days after they are issued. Unused credits are then forfeit.");
    await fill();
    await userEvent.click(screen.getByTestId("trainer-package-expires"));
    await userEvent.type(screen.getByTestId("trainer-package-expiry-days"), "90");
    expect(screen.getByTestId("trainer-package-expiry-forfeit")).toBeChecked();
    await userEvent.click(screen.getByTestId("trainer-package-expiry-refund"));
    await userEvent.click(screen.getByTestId("trainer-package-submit"));
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("account credit or cash"));
    expect(sent()).toBeUndefined();
    await userEvent.click(screen.getByTestId("trainer-package-refund-credit"));
    await userEvent.click(screen.getByTestId("trainer-package-submit"));
    await waitFor(() => expect(sent()).toEqual({ name: "Ten lessons", description: null, trainer_proceeds_cents: 15000, lesson_credits: 10,
      credit_expiry: { expires: true, expires_after_days: 90, at_expiry: "refund", refund_form: "account_credit" } }));
  });

  test("days outside 1 to 1095 are refused before anything is sent", async () => {
    withOptions(true);
    render(<TrainerPackagesPanel />);
    await fill();
    await userEvent.click(await screen.findByTestId("trainer-package-expires"));
    await userEvent.type(screen.getByTestId("trainer-package-expiry-days"), "1096");
    await userEvent.click(screen.getByTestId("trainer-package-submit"));
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("1 to 1095 days"));
    expect(sent()).toBeUndefined();
  });

  test("a sale shows when its credits expire", async () => {
    const sale = { id: "tpp_e", package_name: "Ten lessons", price: 160.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 7,
      credit_expiry: { expires: true, expires_after_days: 30, at_expiry: "forfeit" }, credit_expires_at: "2099-01-01T12:00:00+00:00" };
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: [sale] });
      return Promise.resolve({ data: [] });
    });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-expiry-tpp_e")).toHaveTextContent(/^These credits cover lessons that start before /);
  });
});
