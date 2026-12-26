// FD-2026-09-27-37: the trainer enters what they receive and sees the
// buyer-facing Package Price as they type; the API gets proceeds in cents.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { toast } from "sonner";
import { api } from "../lib/api";
import TrainerPackagesPanel from "./TrainerPackagesPanel";
import { creditLine } from "./PackageCreditHistory";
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

  test("an expired sale with refund terms says the refund waits for the expiry to be applied", async () => {
    const sale = { id: "tpp_r", package_name: "Ten lessons", price: 160.5, status: "active", lesson_credits_total: 10, lesson_credits_remaining: 3,
      activated_at: "2025-01-01T12:00:00+00:00", credit_expiry: { expires: true, expires_after_days: 30, at_expiry: "refund", refund_form: "cash" },
      credit_expires_at: "2025-01-31T12:00:00+00:00" };
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: [sale] });
      return Promise.resolve({ data: [] });
    });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-expiry-tpp_r")).toHaveTextContent(/Refund due as cash once the expiry is applied; you then confirm it here\.$/);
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


// ---------------------------------------------------------------------------
// FF-14-R006: confirming expired credits held at expiry, as cash or account credit
// ---------------------------------------------------------------------------

describe("expired credits held for the trainer's confirmation", () => {
  const held = (entries, over = {}) => ({ id: "tpp_h", package_name: "Ten lessons", price: 160.5, status: "depleted",
    lesson_credits_total: 10, lesson_credits_remaining: 0, purchased_by_user_id: "owner-1",
    refund_due: entries, refund_due_credits: entries.filter(e => e.state === "due").reduce((t, e) => t + e.credits, 0), ...over });
  const CASH = { id: "due-cash", credits: 2, state: "due", refund_form: "cash" };
  const CREDIT = { id: "due-cr", credits: 5, state: "due", refund_form: "account_credit" };
  const C14 = "Account credit can't be confirmed until its value is decided (founder question C14).";

  function serve({ sale, wallets = { status: 404 } }) {
    api.get.mockImplementation((url, config) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: [sale] });
      if (url === "/trainer/credit-wallets") {
        return wallets.status === 200 ? Promise.resolve({ data: wallets.data }) : Promise.reject({ response: { status: wallets.status } });
      }
      if (url === "/trainer/package-purchases/tpp_h/refund-preview") {
        expect(config.params).toEqual({ refund_due_entry_id: "due-cash" });
        return Promise.resolve({ data: { refund_cents: 3000, proceeds_refunded_cents: 3000,
          disclosure: "Refund of $30.00 for Ten lessons (2 lesson credits). The EquineSync platform service fee of $10.50 is retained because a lesson credit was used." } });
      }
      return Promise.resolve({ data: [] });
    });
  }

  test("the held refund is listed with both forms, and the cash part is confirmed through the refund command", async () => {
    serve({ sale: held([CASH, CREDIT]) });
    api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "trainer_package_refund", action: "refund", state: "completed", result: { id: "tpp_h" } } }));
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-due-tpp_h")).toHaveTextContent("Expired credits to return: 2 as cash, 5 as account credit. Waiting for your confirmation.");
    await userEvent.click(screen.getByTestId("trainer-package-due-review-tpp_h"));
    expect(await screen.findByTestId("trainer-package-due-cash-preview-tpp_h")).toHaveTextContent("Buyer receives $30.00");
    expect(screen.getByTestId("trainer-package-due-cash-preview-tpp_h")).toHaveTextContent("platform service fee of $10.50 is retained");
    // Account credit is off on this server (404): its part stays held, with no control.
    expect(screen.getByTestId("trainer-package-due-credit-unavailable-tpp_h")).toHaveTextContent("Account credit is not available yet");
    expect(screen.queryByTestId("trainer-package-due-credit-submit-tpp_h")).toBeNull();
    expect(screen.queryByTestId("trainer-credit-wallets")).toBeNull();
    await userEvent.type(screen.getByTestId("trainer-package-due-reason-tpp_h"), "Expired; refunded per my terms");
    await userEvent.click(screen.getByTestId("trainer-package-due-cash-submit-tpp_h"));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/editor-commands/trainer_package_refund/refund",
      expect.objectContaining({ data: { target_id: "tpp_h", payload: { refund_due_entry_id: "due-cash", reason: "Expired; refunded per my terms" } } }),
      expect.objectContaining({ _expectedUser: "author", _expectedBarn: "barn" })));
  });

  test("confirming as account credit shows the API's refusal while founder question C14 is open", async () => {
    serve({ sale: held([CREDIT]), wallets: { status: 200, data: { wallets: [], spend_scope: null } } });
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: C14 } } });
    render(<TrainerPackagesPanel />);
    await userEvent.click(await screen.findByTestId("trainer-package-due-review-tpp_h"));
    expect(screen.queryByTestId("trainer-package-due-cash-tpp_h")).toBeNull();
    await userEvent.type(await screen.findByTestId("trainer-package-due-reason-tpp_h"), "Expired");
    await waitFor(() => expect(screen.getByTestId("trainer-package-due-credit-submit-tpp_h")).toBeEnabled());
    await userEvent.click(screen.getByTestId("trainer-package-due-credit-submit-tpp_h"));
    expect(await screen.findByTestId("trainer-package-due-credit-error-tpp_h")).toHaveTextContent(C14);
    expect(api.post).toHaveBeenCalledWith("/trainer/package-purchases/tpp_h/refund-due/credit",
      { refund_due_entry_id: "due-cr", reason: "Expired" }, expect.objectContaining({ _expectedUser: "author" }));
    expect(screen.getByTestId("trainer-package-due-sheet-tpp_h")).toBeInTheDocument();  // still open, nothing recorded
    expect(toast.success).not.toHaveBeenCalled();
  });

  test("a recorded credit closes the sheet, and the clients' balances and past credits are shown", async () => {
    toast.success.mockClear();
    let credited = false;
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
      if (url === "/trainer/package-purchases") {
        return Promise.resolve({ data: [credited ? held([{ ...CREDIT, state: "credited", credit_cents: 7500 }]) : held([CREDIT])] });
      }
      if (url === "/trainer/credit-wallets") {
        return Promise.resolve({ data: { spend_scope: null, wallets: credited
          ? [{ wallet_id: "barn|author|owner-1", payer_user_id: "owner-1", payer_name: "Olive Owner", balance_cents: 7500 }] : [] } });
      }
      return Promise.resolve({ data: [] });
    });
    api.post.mockImplementation(() => { credited = true; return Promise.resolve({ data: { ok: true, credit_cents: 7500, credits: 5 } }); });
    render(<TrainerPackagesPanel />);
    await userEvent.click(await screen.findByTestId("trainer-package-due-review-tpp_h"));
    await userEvent.type(await screen.findByTestId("trainer-package-due-reason-tpp_h"), "Expired");
    await waitFor(() => expect(screen.getByTestId("trainer-package-due-credit-submit-tpp_h")).toBeEnabled());
    await userEvent.click(screen.getByTestId("trainer-package-due-credit-submit-tpp_h"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("$75.00 of account credit recorded for the buyer."));
    expect(await screen.findByTestId("trainer-package-sale-credited-tpp_h")).toHaveTextContent("5 expired credits returned as account credit ($75.00)");
    expect(screen.queryByTestId("trainer-package-due-sheet-tpp_h")).toBeNull();
    expect(screen.queryByTestId("trainer-package-sale-due-tpp_h")).toBeNull();
    const list = await screen.findByTestId("trainer-credit-wallets");
    expect(list).toHaveTextContent("Olive Owner");
    expect(list).toHaveTextContent("$75.00");
    expect(list).toHaveTextContent("Spending account credit is not available yet");
  });

  test("a balance reload keeps the sheet and its inputs, disables confirming meanwhile, and re-prices the held cash", async () => {
    let release, sale = held([CASH]);
    const previews = [];
    api.get.mockImplementation((url, config) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
      if (url === "/trainer/package-purchases") {
        const snapshot = sale;
        return release === undefined ? Promise.resolve({ data: [snapshot] }) : new Promise((resolve) => { release = () => resolve({ data: [snapshot] }); });
      }
      if (url === "/trainer/credit-wallets") return Promise.reject({ response: { status: 404 } });
      if (url.endsWith("/refund-preview")) {
        previews.push(config.params);
        const cents = sale.refund_due_credits * 1500;
        return Promise.resolve({ data: { refund_cents: cents, proceeds_refunded_cents: cents, disclosure: "Synthetic" } });
      }
      return Promise.resolve({ data: [] });
    });
    const view = render(<TrainerPackagesPanel purchaseRefreshVersion={0} />);
    await userEvent.click(await screen.findByTestId("trainer-package-due-review-tpp_h"));
    expect(await screen.findByTestId("trainer-package-due-cash-preview-tpp_h")).toHaveTextContent("Buyer receives $30.00");
    await userEvent.type(screen.getByTestId("trainer-package-due-reason-tpp_h"), "Kept through a reload");

    // A lesson undo returns one more credit as a second held cash entry; the reload is slow.
    sale = held([CASH, { id: "due-cash-2", credits: 1, state: "due", refund_form: "cash" }]);
    release = null;
    view.rerender(<TrainerPackagesPanel purchaseRefreshVersion={1} />);
    expect(await screen.findByTestId("trainer-package-due-stale-tpp_h")).toBeInTheDocument();
    expect(screen.getByTestId("trainer-package-due-reason-tpp_h")).toHaveValue("Kept through a reload");
    expect(screen.getByTestId("trainer-package-due-cash-submit-tpp_h")).toBeDisabled();
    expect(screen.queryByTestId("trainer-package-due-cash-preview-tpp_h")).toBeNull();

    await waitFor(() => expect(typeof release).toBe("function"));
    release();
    await waitFor(() => expect(screen.getByTestId("trainer-package-due-cash-preview-tpp_h")).toHaveTextContent("Buyer receives $45.00"));
    expect(screen.queryByTestId("trainer-package-due-stale-tpp_h")).toBeNull();
    expect(screen.getByTestId("trainer-package-due-reason-tpp_h")).toHaveValue("Kept through a reload");
    expect(previews.every((p) => p.refund_due_entry_id === "due-cash")).toBe(true);
  });

  test("a credit request with no answer says the outcome is unknown and re-reads the purchase", async () => {
    serve({ sale: held([CREDIT]), wallets: { status: 200, data: { wallets: [], spend_scope: null } } });
    api.post.mockRejectedValue(new Error("Network Error"));
    render(<TrainerPackagesPanel />);
    await userEvent.click(await screen.findByTestId("trainer-package-due-review-tpp_h"));
    await userEvent.type(await screen.findByTestId("trainer-package-due-reason-tpp_h"), "Expired");
    await waitFor(() => expect(screen.getByTestId("trainer-package-due-credit-submit-tpp_h")).toBeEnabled());
    const reads = api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases").length;
    await userEvent.click(screen.getByTestId("trainer-package-due-credit-submit-tpp_h"));
    expect(await screen.findByTestId("trainer-package-due-credit-error-tpp_h")).toHaveTextContent("couldn't confirm whether the account credit was recorded");
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases").length).toBeGreaterThan(reads));
  });

  test("a purchase on hold shows its held refund without a confirm control", async () => {
    serve({ sale: held([CASH], { financial_projection: { hold: true } }) });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-due-hold-tpp_h")).toHaveTextContent("needs review");
    expect(screen.queryByTestId("trainer-package-due-review-tpp_h")).toBeNull();
  });

  test("only one refund sheet is open at a time", async () => {
    const active = { id: "tpp_a", package_name: "Five lessons", price: 80, status: "active", lesson_credits_total: 5,
      lesson_credits_remaining: 5, stripe_payment_intent_id: "pi_a" };
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: [active, held([CASH])] });
      if (url === "/trainer/credit-wallets") return Promise.reject({ response: { status: 404 } });
      if (url.endsWith("/refund-preview")) return Promise.resolve({ data: { refund_cents: 3000, proceeds_refunded_cents: 3000, disclosure: "Synthetic" } });
      return Promise.resolve({ data: [] });
    });
    render(<TrainerPackagesPanel />);
    await userEvent.click(await screen.findByTestId("trainer-package-due-review-tpp_h"));
    expect(await screen.findByTestId("trainer-package-due-sheet-tpp_h")).toBeInTheDocument();
    expect(screen.getByTestId("trainer-package-refund-tpp_a")).toBeDisabled();
  });

  test("nothing is offered for entries already settled", async () => {
    serve({ sale: held([{ ...CASH, state: "refunded" }, { ...CREDIT, state: "credited", credit_cents: 7500 }], { status: "refunded" }) });
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-credited-tpp_h")).toBeInTheDocument();
    expect(screen.queryByTestId("trainer-package-sale-due-tpp_h")).toBeNull();
    expect(screen.queryByTestId("trainer-package-due-review-tpp_h")).toBeNull();
  });
});

// FF-14-R007 (a): the trainer reads, on each purchase, the lesson each credit was used on and any credit given back.
test("each purchase opens its credit history on the purchase's barn clock", async () => {
  const uses = [{ lesson_id: "l1", kind: "lesson", lesson_start: "2026-12-02T16:00:00+00:00", used_at: "2026-12-02T17:30:00+00:00", returned: false, returned_at: null, returned_to: null },
    { lesson_id: "l2", kind: "lesson", lesson_start: "2026-12-09T16:00:00+00:00", used_at: "2026-12-09T17:30:00+00:00", returned: true, returned_at: "2026-12-10T09:00:00+00:00", returned_to: "balance" }];
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({data:{source_version:"source-v1"}});
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
    if (url === "/trainer/package-purchases") return Promise.resolve({ data: [
      { id: "tpp_h", package_name: "Consult", price: 1, status: "active", lesson_credits_total: 4, lesson_credits_remaining: 3, barn_timezone: "America/Denver", credit_uses: uses },
      { id: "tpp_none", package_name: "Consult", price: 1, status: "active", lesson_credits_total: 4, lesson_credits_remaining: 4 },
    ] });
    return Promise.resolve({ data: [] });
  });
  render(<TrainerPackagesPanel />);
  const history = await screen.findByTestId("trainer-package-sale-history-tpp_h");
  expect(history).toHaveTextContent("1 credit used, 1 returned");
  await userEvent.click(within(history).getByRole("button", { name: "Credit History" }));
  expect(within(history).getAllByRole("listitem").map((item) => item.textContent)).toEqual(uses.map((use) => creditLine(use, "America/Denver")));
  expect(screen.queryByTestId("trainer-package-sale-history-tpp_none")).toBeNull();
});

describe("FF-14-R007 (b) removing unused credits", () => {
  const sale = (changes = {}) => ({ id: "tpp_r", package_name: "Ten Lessons", price: 1, status: "active", lesson_credits_total: 10,
    lesson_credits_remaining: 4, credit_uses: [], credit_removals: [], ...changes });
  let sales;
  beforeEach(() => {
    sales = [sale()];
    api.get.mockImplementation((url) => {
      if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
      if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
      if (url === "/trainer/package-purchases") return Promise.resolve({ data: sales });
      return Promise.resolve({ data: [] });
    });
  });
  const reads = () => api.get.mock.calls.filter(([url]) => url === "/trainer/package-purchases").length;
  const open = async () => {
    render(<TrainerPackagesPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove Credits from Ten Lessons" }));
    return within(screen.getByTestId("trainer-package-remove-sheet-tpp_r"));
  };
  const fill = async (sheet, credits = "2", reason = "Missed lesson on 2 December") => {
    await userEvent.clear(sheet.getByLabelText("Credits to remove"));
    await userEvent.type(sheet.getByLabelText("Credits to remove"), credits);
    await userEvent.type(sheet.getByLabelText("Reason the buyer will read"), reason);
    await userEvent.click(sheet.getByLabelText("I understand these credits can’t be refunded or given back."));
  };

  test("while a removal is open, the other purchase actions say why they wait", async () => {
    await open();
    expect(screen.getByRole("button", { name: "Remove Credits from Ten Lessons" })).toBeDisabled();
    expect(screen.getByText("Finish or cancel removing credits before starting anything else.")).toBeVisible();
    expect(screen.queryByText(/Finish or cancel the current refund/)).not.toBeInTheDocument();
  });

  test("the trainer removes credits with a reason, against the balance they read, once", async () => {
    const sheet = await open();
    expect(sheet.getByText(/has 4 credits left/)).toBeVisible();
    expect(sheet.getByText(/gone for good: they can’t be refunded or given back/)).toBeVisible();
    await userEvent.type(sheet.getByLabelText("Reason the buyer will read"), "Missed lesson");
    expect(sheet.getByRole("button", { name: "Remove Credits" })).toBeDisabled();  // not until it's understood
    await userEvent.clear(sheet.getByLabelText("Reason the buyer will read"));
    await fill(sheet);
    api.post.mockImplementation(async (url, body) => {
      sales = [sale({ lesson_credits_remaining: 2 })];
      return { data: { credits_removed: body.credits, lesson_credits_remaining: 2, notice: "written" } };
    });
    const before = reads();
    await userEvent.click(sheet.getByRole("button", { name: "Remove Credits" }));
    await waitFor(() => expect(screen.queryByTestId("trainer-package-remove-sheet-tpp_r")).toBeNull());
    expect(api.post).toHaveBeenCalledTimes(1);
    const [path, body, config] = api.post.mock.calls[0];
    expect(path).toBe("/trainer/package-purchases/tpp_r/remove-credits");
    expect(body).toEqual({ request_id: expect.stringMatching(/^.{8,128}$/), credits: 2, reason: "Missed lesson on 2 December", remaining_seen: 4 });
    expect(config).toMatchObject({ _expectedUser: "author", _expectedBarn: "barn" });
    expect(toast.success).toHaveBeenCalledWith("2 credits removed. The buyer’s notice is in their notices.");
    expect(sheet.queryByText(/sent/i)).toBeNull();
    await waitFor(() => expect(reads()).toBe(before + 1));
  });

  test.each([
    ["owed", "1 credit removed. The buyer’s notice isn’t written yet. It will be tried again."],
    [undefined, "1 credit removed."],
    ["sent", "1 credit removed."],
  ])("a notice of %s says only what the server confirmed", async (notice, words) => {
    toast.success.mockClear();
    const sheet = await open();
    expect(sheet.getByText(/The buyer is told in their notices/)).toBeVisible();
    await fill(sheet, "1");
    api.post.mockResolvedValueOnce({ data: { credits_removed: 1, lesson_credits_remaining: 3, notice } });
    await userEvent.click(sheet.getByRole("button", { name: "Remove Credits" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith(words);
  });

  test.each([["0"], ["5"], ["1.5"], ["two"]])("a count of %s, outside what is left, is never sent", async (credits) => {
    const sheet = await open();
    await fill(sheet, credits);
    expect(sheet.getByRole("button", { name: "Remove Credits" })).toBeDisabled();
  });

  test("a lost answer is checked with the same request, and a refusal then never says nothing was removed", async () => {
    const sheet = await open();
    await fill(sheet);
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    await userEvent.click(sheet.getByRole("button", { name: "Remove Credits" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("We couldn’t confirm this removal. Check again. It won’t be removed twice.");
    expect(sheet.queryByRole("button", { name: "Cancel" })).toBeNull();
    api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Not your purchase." } } });
    await userEvent.click(sheet.getByRole("button", { name: "Check Again" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("We couldn’t confirm whether credits were removed. Check the purchase before you try again.");
    expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
    expect(screen.queryByText(/No credits were removed|Not your purchase/)).toBeNull();
  });

  test("a refusal shows the server's words and reads the purchases again", async () => {
    const sheet = await open();
    await fill(sheet);
    const before = reads();
    api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "package_credits_booked", effect: "not_recorded",
      message: "Booked lessons will use 3 credits from this purchase. You can remove up to 1." } } } });
    await userEvent.click(sheet.getByRole("button", { name: "Remove Credits" }));
    expect(await sheet.findByRole("alert")).toHaveTextContent("You can remove up to 1.");
    await waitFor(() => expect(reads()).toBe(before + 1));
    expect(sheet.getByRole("button", { name: "Remove Credits" })).toBeInTheDocument();
  });

  test.each([
    ["an older server that lists no removals", { credit_removals: undefined }],
    ["a purchase on hold", { financial_projection: { hold: "A financial action needs confirmation." } }],
    ["a purchase with no credits left", { lesson_credits_remaining: 0, status: "depleted" }],
    ["a pending purchase", { status: "pending" }],
  ])("%s offers no removal", async (_name, changes) => {
    sales = [sale(changes)];
    render(<TrainerPackagesPanel />);
    expect(await screen.findByTestId("trainer-package-sale-tpp_r")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Remove Credits/ })).toBeNull();
  });
});
