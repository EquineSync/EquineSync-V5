// The screens inside the app's shell that never show the chat button: payment and the screens a payment returns to,
// anything signed or agreed, and the account's security. Sign-in, sign-up and the password pages sit outside the
// shell, so the button is never there. The chat's own page is here too: the chat is already open on it.
//
// Matching ignores case and a trailing slash, as the router does. A prefix entry covers its own path and every path
// under it; an exact entry covers only itself (the account page, but not the private drafts under it).

export const ASSISTANT_PATH = "/assistant";

export const HIDDEN_PREFIXES = Object.freeze([
  ASSISTANT_PATH,
  // Choosing and paying for a plan, and the screens a payment returns to.
  "/billing/subscription",
  "/billing/success",
  "/billing/invoices",
  "/billing/provider-invoices",
  "/billing/trainer-packages",
  // Signatures and agreements.
  "/forms-signatures",
  "/owner-documents",
  "/emergency-care-clause",
  // The data export and the account's deletion.
  "/settings/your-data",
]);

// Sessions, two-step sign-in and the linked Google account.
export const HIDDEN_EXACT = Object.freeze(["/account"]);

function normalise(pathname) {
  const path = String(pathname || "").trim().toLowerCase();
  return path.length > 1 ? path.replace(/\/+$/, "") : path;
}

export function hidesChatButton(pathname) {
  const path = normalise(pathname);
  return HIDDEN_EXACT.includes(path)
    || HIDDEN_PREFIXES.some((entry) => path === entry || path.startsWith(`${entry}/`));
}
