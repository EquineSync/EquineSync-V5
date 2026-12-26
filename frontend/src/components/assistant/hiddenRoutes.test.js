// The screens that never show the chat button (hiddenRoutes.js). Each entry is checked against the app's own routes,
// so a renamed screen cannot quietly start showing the button.
import fs from "fs";
import path from "path";
import { ASSISTANT_PATH, HIDDEN_EXACT, HIDDEN_PREFIXES, hidesChatButton } from "./hiddenRoutes";

const APP = fs.readFileSync(path.resolve(__dirname, "../../App.js"), "utf8");
const ROUTES = [...APP.matchAll(/<Route path="([^"]+)"/g)].map((found) => found[1]);

test("each entry names a screen the app has", () => {
  expect(ROUTES.length).toBeGreaterThan(100);
  const missing = [...HIDDEN_PREFIXES, ...HIDDEN_EXACT]
    .filter((entry) => !ROUTES.some((route) => route === entry || route.startsWith(`${entry}/`)));
  expect(missing).toEqual([]);
  expect(ROUTES).toContain(ASSISTANT_PATH);
});

test.each([
  // Payment and the screens it returns to.
  "/billing/subscription", "/billing/success", "/billing/invoices/inv-1", "/billing/provider-invoices/pi-2",
  "/billing/trainer-packages/tp-3",
  // Signatures and agreements.
  "/forms-signatures", "/owner-documents", "/emergency-care-clause",
  // Security.
  "/account", "/settings/your-data",
  // The chat itself.
  "/assistant",
  // Case and a trailing slash, as the router reads them.
  "/Account/", "/BILLING/SUCCESS", "/forms-signatures/",
])("%s never shows the button", (route) => {
  expect(hidesChatButton(route)).toBe(true);
});

test.each([
  "/", "/horses", "/horses/h-1", "/tasks", "/today", "/messages", "/billing", "/billing/drafts", "/my-bills",
  "/payments", "/ai-automation", "/account/private-drafts", "/accounts", "/assistants", "/billing/successes",
  "", undefined, null,
])("%s shows it", (route) => {
  expect(hidesChatButton(route)).toBe(false);
});
