import axios from "axios";
import { sealRecovery } from "./recoveryLifecycle";
import { redirectToLoginAfterExpiry } from "./loginReturn";
import { answerLostDevice, keptLostDeviceProof, LOST_DEVICE_NOTICE } from "./deviceClear";
import { GUARDIAN_MANAGED_MESSAGE } from "./guardianManaged";
import { allowedWhilePaymentRequired } from "./paymentGatePaths";
import { TERMS_HOLD_EVENT, isTermsHoldRefusal } from "./termsHold";
import { invoiceDollars } from "./invoiceFinancialProjection";
import { noteDeparture, reportOutcome } from "./saveOutcome";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND_URL}/api`;

const ACCESS_KEY  = "equine_token";
const REFRESH_KEY = "equine_refresh_token";
let confirmedAccessToken = null;
let confirmedRefreshToken = null;
let identityValidationRequired = false;

// Observation only: callers re-read the public identity/barn getters. Signals
// carry no payload, may repeat (including no-op or failed storage attempts),
// and never request authentication, recovery, navigation or revalidation.
const authorityListeners = new Set();
export const subscribeAuthorityChanges = (listener) => {
  if (typeof listener !== "function") throw new TypeError("An authority listener must be a function.");
  // Each subscription owns its cleanup, even for the same callback.
  const subscription = () => listener();
  authorityListeners.add(subscription);
  return () => { authorityListeners.delete(subscription); };
};
const notifyAuthorityChanges = () => {
  // New subscriptions wait for the next signal; cleanup takes effect at once.
  for (const subscription of [...authorityListeners]) {
    if (!authorityListeners.has(subscription)) continue;
    try { subscription(); } catch { /* An observer must never interrupt an identity barrier. */ }
  }
};

export const tokens = {
  getAccess: () => localStorage.getItem(ACCESS_KEY),
  getRefresh: () => localStorage.getItem(REFRESH_KEY),
  set: ({ token, refresh_token }) => {
    try {
      if (token) { localStorage.setItem(ACCESS_KEY, token); confirmedAccessToken = token; }
      if (refresh_token) { localStorage.setItem(REFRESH_KEY, refresh_token); confirmedRefreshToken = refresh_token; }
    } finally { notifyAuthorityChanges(); }
  },
  clear: () => {
    try {
      confirmedAccessToken = null;
      confirmedRefreshToken = null;
      boundUserId = null;
      boundBarnId = null;
      localStorage.removeItem(ACCESS_KEY);
      localStorage.removeItem(REFRESH_KEY);
      identityValidationRequired = false;
    } finally { notifyAuthorityChanges(); }
  },
};

export const api = axios.create({ baseURL: API });
// Memory only. A queued/private write captured for one authenticated person
// must not replay through a later person's token, even in the same barn.
let currentSessionIdentity = null;
let identityVersion = 0;
// The person (and active barn) the confirmed credentials were confirmed for.
// Survives a page hide and an own-tab token refresh, so an unanswered identity
// check can tell whether the cached account still owns these credentials in
// this barn (FF-39-R005). Anything else that re-binds the credentials drops it.
let boundUserId = null;
let boundBarnId = null;
export const SESSION_INVALIDATED_EVENT = "equine:session-invalidated";
const credentialsCurrent = () => tokens.getAccess() === confirmedAccessToken && tokens.getRefresh() === confirmedRefreshToken;
export const sessionIdentity = {
  get: () => currentSessionIdentity,
  version: () => identityVersion,
  credentialsCurrent,
  boundUser: () => (credentialsCurrent() && boundBarnId === activeBarn.get() ? boundUserId : null),
  set: (user) => {
    try {
      identityVersion += 1;
      boundUserId = user?.id || null;
      boundBarnId = user?.id ? activeBarn.get() : null;
      currentSessionIdentity = user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null;
      confirmedAccessToken = user?.id ? tokens.getAccess() : null;
      confirmedRefreshToken = user?.id ? tokens.getRefresh() : null;
      identityValidationRequired = !user?.id && Boolean(tokens.getAccess());
    } finally { notifyAuthorityChanges(); }
  },
  // Binding credentials here does not authorize domain requests. Only a
  // current /auth/me result, a successful sign-in, or (FF-39-R005) an
  // unanswered check whose credentials and barn are still bound to the same
  // confirmed person may release this barrier.
  beginValidation: () => {
    try {
      identityVersion += 1; currentSessionIdentity = null; identityValidationRequired = true;
      // Credentials changed elsewhere, or the barn did: whoever they belong to
      // now is unconfirmed, so the old owner must not carry over to them.
      // Unreadable storage counts as changed.
      let sameOwner = false;
      try { sameOwner = credentialsCurrent() && boundBarnId === activeBarn.get(); }
      finally { if (!sameOwner) { boundUserId = null; boundBarnId = null; } }
      confirmedAccessToken = tokens.getAccess(); confirmedRefreshToken = tokens.getRefresh();
      return { version: identityVersion, barnId: activeBarn.get() };
    } finally { notifyAuthorityChanges(); }
  },
  validationCurrent: (ticket) => ticket?.version === identityVersion && credentialsCurrent() && ticket.barnId === activeBarn.get(),
  invalidate: (notify = true) => {
    identityVersion += 1; currentSessionIdentity = null; identityValidationRequired = true;
    notifyAuthorityChanges();
    if (notify && typeof window !== "undefined") window.dispatchEvent(new Event(SESSION_INVALIDATED_EVENT));
  },
};

// FD-2026-10-05-50: one sign-in, several barns. The barn the person chose to
// work in travels on every request; the server checks the membership each
// time, so this is a preference, never a permission.
const ACTIVE_BARN_KEY = "equine_active_barn";
export const activeBarn = {
  get: () => { try { return localStorage.getItem(ACTIVE_BARN_KEY) || null; } catch { return null; } },
  set: (barnId) => { try { if (barnId) localStorage.setItem(ACTIVE_BARN_KEY, barnId); else localStorage.removeItem(ACTIVE_BARN_KEY); } catch { /* storage unavailable */ } finally { notifyAuthorityChanges(); } },
  clear: () => { try { localStorage.removeItem(ACTIVE_BARN_KEY); } catch { /* storage unavailable */ } finally { notifyAuthorityChanges(); } },
};

// Google linking and unlinking are writes by the current signed-in account.
const sessionIndependentAuth = config => {
  const url = config?.url || "";
  if (/^\/?auth\/google\/(?:link|unlink)(?:\/|$)/.test(url)) return false;
  if (url === "/auth/mfa/step-up" && config._expectedUser) return false;
  return /^\/?auth\//.test(url);
};

// A request stopped here was not sent (or, as the retry after a 401, follows a send the server refused before any
// handler ran), so nothing it asked for can have been written; `notSent` says so to a caller that must tell "not
// sent" from "sent, but no usable answer" (CareNeedHelp's settings save). Errors the response interceptor passes on
// or raises below do not carry it, whether or not their request went: such a caller treats them as possibly written.
const notSent = (message) => Object.assign(new Error(message), { notSent: true });
api.interceptors.request.use((config) => {
  const authEndpoint = sessionIndependentAuth(config);
  // Capture authority on the first dispatch, then keep it on every retry.
  // A body created in one session must never inherit a replacement token.
  if (!authEndpoint && currentSessionIdentity && !config._expectedUser) {
    config._expectedUser = currentSessionIdentity.userId;
    config._expectedBarn = activeBarn.get() || currentSessionIdentity.barnId;
  }
  if (!authEndpoint && currentSessionIdentity && config._expectedSessionVersion === undefined) config._expectedSessionVersion = identityVersion;
  if (!authEndpoint && currentSessionIdentity && !credentialsCurrent()) {
    sealRecovery(); sessionIdentity.invalidate();
    return Promise.reject(notSent("The signed-in session changed in another tab. Reload to confirm your access."));
  }
  if (!authEndpoint && identityValidationRequired) return Promise.reject(notSent("Confirm the current signed-in session before continuing."));
  if (config._expectedSessionVersion !== undefined && config._expectedSessionVersion !== identityVersion) return Promise.reject(notSent("This request belongs to an earlier confirmed session."));
  if (config._expectedUser && currentSessionIdentity?.userId !== config._expectedUser) return Promise.reject(notSent("This saved work belongs to another session."));
  const token = tokens.getAccess();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  const barn = activeBarn.get();
  if (config._expectedBarn) {
    if ((barn || currentSessionIdentity?.barnId) !== config._expectedBarn) return Promise.reject(notSent("The queued work belongs to another active barn."));
    config.headers["X-Active-Barn"] = config._expectedBarn;
  } else if (barn) config.headers["X-Active-Barn"] = barn;
  return noteDeparture(config);   // FF-39-R004: whether it left with no connection (lib/saveOutcome.js)
});

// Sent with no session, as a refresh is: the lost-device question (lib/deviceClear.js) comes from a device whose
// session has just been refused.
const LOST_QUESTION_TIMEOUT_MS = 10000;   // past this it counts as no answer, and is asked again at the next start
const postWithoutSession = (path, body) => axios.post(`${API}${path}`, body, { timeout: LOST_QUESTION_TIMEOUT_MS });
// One question at a time per refused token, however many requests were waiting on its refresh.
let lostQuestion = null;
const askIfLost = (refreshToken) => {
  if (lostQuestion?.token !== refreshToken) {
    const question = { token: refreshToken };
    question.answer = answerLostDevice(refreshToken, { post: postWithoutSession, held: tokens.getRefresh })
      .finally(() => { if (lostQuestion === question) lostQuestion = null; });
    lostQuestion = question;
  }
  return lostQuestion.answer;
};
// FF-39-R009: a lost-device question this device kept is asked again when the app next starts, and before a sign-in.
// It is the same question a refused request asks for that token (askIfLost), so the two are asked once. A yes clears
// the device (a sign-in made on it while the question was out included) and opens the sign-in page with the reason.
export const resumeLostDeviceClear = async () => {
  const proof = keptLostDeviceProof();
  if (!proof) return false;
  const answer = await askIfLost(proof);
  if (answer) {
    sessionIdentity.set(null); tokens.clear();
    redirectToLoginAfterExpiry(undefined, answer === "cleared" ? { notice: LOST_DEVICE_NOTICE } : undefined);
  }
  return answer;
};

// One refresh per exact confirmed session (deduplicates its 401 storm without
// making a new account await an older account's unresolved request).
let refreshInFlight = null;

const doRefresh = async () => {
  const refresh_token = tokens.getRefresh();
  const access_token = tokens.getAccess();
  const identity = currentSessionIdentity;
  const version = identityVersion;
  if (!refresh_token) throw new Error("no_refresh_token");
  const changedSession = () => tokens.getRefresh() !== refresh_token || tokens.getAccess() !== access_token ||
    currentSessionIdentity !== identity || identityVersion !== version;
  const sessionChangedError = () => {
    const error = new Error("The signed-in session changed during refresh."); error.sessionChanged = true; return error;
  };
  // FF-39-R005: rotate only credentials this tab confirmed. Another tab's newer
  // sign-in is not ours to refresh, and whose it is stays unconfirmed here.
  if (!credentialsCurrent()) { boundUserId = null; boundBarnId = null; throw sessionChangedError(); }
  try {
    const { data } = await axios.post(`${API}/auth/refresh`, { refresh_token });
    if (changedSession()) throw sessionChangedError();
    tokens.set({ token: data.token, refresh_token: data.refresh_token });
    // The refreshed session belongs to someone other than the confirmed owner:
    // forget the owner and hold every request until identity is confirmed.
    if (data?.user?.id && boundUserId && data.user.id !== boundUserId) {
      boundUserId = null; boundBarnId = null; sessionIdentity.invalidate();
      throw sessionChangedError();
    }
    return data;
  } catch (error) {
    // A rejection from an older session is no more authoritative than an old
    // successful response: neither may clear a newly signed-in person's work.
    if (changedSession()) throw sessionChangedError();
    throw error;
  }
};

const requestContextIsCurrent = (config) => {
  const authEndpoint = sessionIndependentAuth(config);
  if (!authEndpoint && currentSessionIdentity && !credentialsCurrent()) {
    sealRecovery(); sessionIdentity.invalidate(); return false;
  }
  return (authEndpoint || !identityValidationRequired)
    && (config?._expectedSessionVersion === undefined || config._expectedSessionVersion === identityVersion)
    && (!config?._expectedUser || config._expectedUser === currentSessionIdentity?.userId)
    && (!config?._expectedBarn || config._expectedBarn === (activeBarn.get() || currentSessionIdentity?.barnId));
};
// What came back for a request sent before the session, its identity version or the barn moved is refused here, so
// whether the server applied that request is not known. Each such error is marked refusedOnReturn, which tells it apart
// from a refusal before sending, for which nothing was sent. (DelegationCard shows no failure toast for a marked error.)
const refusedOnReturn = (message) => Object.assign(new Error(message), { refusedOnReturn: true });
api.interceptors.response.use(
  (r) => { if (!requestContextIsCurrent(r.config)) return Promise.reject(refusedOnReturn("The response belongs to an earlier session or barn.")); reportOutcome(r.config); return r; },
  async (error) => {
    // A local request barrier has no dispatched config or server response.
    if (!error?.config) return Promise.reject(error);
    const original = error?.config || {};
    const status = error?.response?.status;
    if (!requestContextIsCurrent(original)) return Promise.reject(refusedOnReturn("The request belongs to an earlier session or barn."));
    reportOutcome(original, error);   // FF-39-R004: a press with no answer and no connection says so (lib/saveOutcome.js)
    // The chosen barn is no longer one this person belongs to (the membership
    // ended): fall back to the home barn rather than fail every request.
    if (status === 403 && error?.response?.data?.detail === "You are not a member of that barn" && activeBarn.get()) {
      await sealRecovery();
      activeBarn.clear();
      if (typeof window !== "undefined") window.location.reload();
      return Promise.reject(error);
    }
    // #1587 PR 5b: the server holds a person with no Terms agreement on record. Say so to the app (TermsGate re-reads
    // the account and shows the agreement in place); the caller still gets the refusal, and nothing reloads.
    if (isTermsHoldRefusal(error) && typeof window !== "undefined") window.dispatchEvent(new Event(TERMS_HOLD_EVENT));
    // Founder, 10 Nov 2026: the server refuses a self-serve owner with no paid plan in force (core/paywall_gate.py).
    // The pages it may still use (lib/paymentGatePaths.js) keep it there: a shell fetch refused there is left alone.
    if (status === 402 && error?.response?.data?.detail?.code === "payment_required" && typeof window !== "undefined"
        && !allowedWhilePaymentRequired(window.location.pathname)) {
      window.location.assign("/billing/subscription");
      return Promise.reject(error);
    }
    const isAuthEndpoint =
      original.url && (original.url.includes("/auth/login") ||
                       (original.method === "post" && original.url.startsWith("/auth/google/")) ||
                       original.url.includes("/auth/refresh") ||
                       original.url.includes("/auth/register"));
    if (status === 401 && !original._retried && !isAuthEndpoint && tokens.getRefresh()) {
      original._retried = true;
      const refreshIdentity = currentSessionIdentity;
      const refreshToken = tokens.getRefresh();
      const refreshAccess = tokens.getAccess();
      const refreshVersion = identityVersion;
      const sameRefreshSession = () => currentSessionIdentity === refreshIdentity && tokens.getRefresh() === refreshToken &&
        tokens.getAccess() === refreshAccess && identityVersion === refreshVersion;
      try {
        if (!refreshInFlight || refreshInFlight.identity !== refreshIdentity || refreshInFlight.version !== refreshVersion ||
            refreshInFlight.access !== refreshAccess || refreshInFlight.refresh !== refreshToken) {
          const flight = { identity: refreshIdentity, version: refreshVersion, access: refreshAccess, refresh: refreshToken };
          flight.promise = doRefresh().finally(() => { if (refreshInFlight === flight) refreshInFlight = null; });
          refreshInFlight = flight;
        }
        await refreshInFlight.promise;
        // A write with no command key (_renewOnly) is never sent again: a second send could record it twice. The
        // session is renewed for it, and it is refused as it was, marked renewed, so its screen can ask for the press.
        if (original._renewOnly) return Promise.reject(Object.assign(error, { renewed: true }));
        const token = tokens.getAccess();
        original.headers = { ...(original.headers || {}), Authorization: `Bearer ${token}` };
        return api(original);
      } catch (refreshErr) {
        if (refreshErr.sessionChanged || !sameRefreshSession()) return Promise.reject(refreshErr);
        // FF-39-R005: only the server refusing the refresh ends the session. No
        // answer (offline, timeout), a rate limit or a server fault keeps it.
        const refused = refreshErr?.response?.status;
        if (refused !== 401 && refused !== 403) return Promise.reject(refreshErr);
        await sealRecovery();
        if (!sameRefreshSession()) return Promise.reject(refreshErr);
        // FF-39-R009: a device its owner reported lost clears what the app kept here (lib/deviceClear.js). Any other
        // refused session keeps it, locked, unless a newer sign-in took over while the question was out.
        const lost = await askIfLost(refreshToken);
        if (!lost && !sameRefreshSession()) return Promise.reject(refreshErr);
        sessionIdentity.set(null);
        tokens.clear();
        // Founder answer 13: a child's login a guardian now manages ends with that reason on the sign-in page.
        // The reason is given only when everything is gone; a clearing left incomplete is tried again at the next start.
        if (lost === "cleared") redirectToLoginAfterExpiry(undefined, { notice: LOST_DEVICE_NOTICE });
        else if (lost) redirectToLoginAfterExpiry();
        else if (refreshErr?.response?.data?.detail === GUARDIAN_MANAGED_MESSAGE) redirectToLoginAfterExpiry(undefined, { notice: GUARDIAN_MANAGED_MESSAGE });
        else redirectToLoginAfterExpiry();
        return Promise.reject(refreshErr);
      }
    }
    // Founder answer 13: the server ended a session that has no refresh token to try (none was stored, or it was
    // already used) because a guardian now manages this child's login. Say so on the sign-in page, as the refresh
    // path does, rather than leave the child on a screen that silently stops working.
    if (status === 401 && !isAuthEndpoint && error?.response?.data?.detail === GUARDIAN_MANAGED_MESSAGE && tokens.getAccess()) {
      const endedAccess = tokens.getAccess();
      await sealRecovery();
      if (tokens.getAccess() !== endedAccess) return Promise.reject(error);   // a newer session took over meanwhile
      sessionIdentity.set(null);
      tokens.clear();
      redirectToLoginAfterExpiry(undefined, { notice: GUARDIAN_MANAGED_MESSAGE });
    }
    return Promise.reject(error);
  },
);

// A date-only value ("2026-09-17") is a calendar day, not an instant. `new
// Date("2026-09-17")` parses it as UTC midnight, which every US timezone shows
// as the day before (WS-C audit, 20 Sep 2026). Parse it as a local day instead;
// anything with a time part keeps the instant it carries.
const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
export const parseDate = (s) => {
  if (s instanceof Date) return s;
  const m = typeof s === "string" ? DATE_ONLY.exec(s.trim()) : null;
  if (m) return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  return new Date(s);
};
export const fmtDate = (s) => {
  if (!s) return "—";
  const d = parseDate(s);
  if (isNaN(d)) return s;
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
};
export const fmtTime = (s) => {
  if (!s) return "—";
  const d = parseDate(s);
  if (isNaN(d)) return s;
  return d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
};
// G1 A17 (WS-C sweep): one date-time formatter for every page that used to
// build its own on `new Date(s)`; `empty` is the page's own wording for a
// missing value ("TBD", "Open", "No due time").
export const fmtDateTime = (s, empty = "—") => {
  if (!s) return empty;
  const d = parseDate(s);
  if (isNaN(d)) return s;
  return d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};
// G1 A17: quantity and unit are two values. "12" and "50lb bags" must never
// read as "1250lb bags", so a unit that starts with a digit is joined with ×.
export const quantityParts = (quantity, unit) => {
  const n = Number(quantity ?? 0);
  const u = String(unit || "").trim();
  return { quantity: Number.isFinite(n) ? String(n) : String(quantity ?? 0), unit: u && /^\d/.test(u) ? `× ${u}` : u };
};
export const fmtQuantity = (quantity, unit) => {
  const parts = quantityParts(quantity, unit);
  return parts.unit ? `${parts.quantity} ${parts.unit}` : parts.quantity;
};
// A dollar amount, printed as an invoice prints it, cents included ("$45.00", "$1,234.50"): a catalogue price, a
// charge or a cost reads the same here as on the bill it goes on.
export const money = (n) => invoiceDollars(n);

/** Fire-and-forget analytics event. Silently no-ops on failure. */
export const track = (name, props = {}) => {
  api.post("/events", { name, props }).catch(() => {});
};
