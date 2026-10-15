import axios from "axios";
import { sealRecovery } from "./recoveryLifecycle";
import { redirectToLoginAfterExpiry } from "./loginReturn";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND_URL}/api`;

const ACCESS_KEY  = "equine_token";
const REFRESH_KEY = "equine_refresh_token";
let confirmedAccessToken = null;

export const tokens = {
  getAccess: () => localStorage.getItem(ACCESS_KEY),
  getRefresh: () => localStorage.getItem(REFRESH_KEY),
  set: ({ token, refresh_token }) => {
    if (token) { localStorage.setItem(ACCESS_KEY, token); confirmedAccessToken = token; }
    if (refresh_token) localStorage.setItem(REFRESH_KEY, refresh_token);
  },
  clear: () => {
    confirmedAccessToken = null;
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
  },
};

export const api = axios.create({ baseURL: API });
// Memory only. A queued/private write captured for one authenticated person
// must not replay through a later person's token, even in the same barn.
let currentSessionIdentity = null;
export const sessionIdentity = {
  get: () => currentSessionIdentity,
  set: (user) => { currentSessionIdentity = user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; confirmedAccessToken = user?.id ? tokens.getAccess() : null; },
};

// FD-2026-10-05-50: one sign-in, several barns. The barn the person chose to
// work in travels on every request; the server checks the membership each
// time, so this is a preference, never a permission.
const ACTIVE_BARN_KEY = "equine_active_barn";
export const activeBarn = {
  get: () => { try { return localStorage.getItem(ACTIVE_BARN_KEY) || null; } catch { return null; } },
  set: (barnId) => { try { if (barnId) localStorage.setItem(ACTIVE_BARN_KEY, barnId); else localStorage.removeItem(ACTIVE_BARN_KEY); } catch { /* storage unavailable */ } },
  clear: () => { try { localStorage.removeItem(ACTIVE_BARN_KEY); } catch { /* storage unavailable */ } },
};

api.interceptors.request.use((config) => {
  const authEndpoint = /^\/?auth\//.test(config.url || "");
  // Capture authority on the first dispatch, then keep it on every retry.
  // A body created in one session must never inherit a replacement token.
  if (!authEndpoint && currentSessionIdentity && !config._expectedUser) {
    config._expectedUser = currentSessionIdentity.userId;
    config._expectedBarn = activeBarn.get() || currentSessionIdentity.barnId;
  }
  if (!authEndpoint && currentSessionIdentity && tokens.getAccess() !== confirmedAccessToken) {
    sealRecovery(); sessionIdentity.set(null);
    return Promise.reject(new Error("The signed-in session changed in another tab. Reload to confirm your access."));
  }
  if (config._expectedUser && currentSessionIdentity?.userId !== config._expectedUser) return Promise.reject(new Error("This saved work belongs to another session."));
  const token = tokens.getAccess();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  const barn = activeBarn.get();
  if (config._expectedBarn) {
    if ((barn || currentSessionIdentity?.barnId) !== config._expectedBarn) return Promise.reject(new Error("The queued work belongs to another active barn."));
    config.headers["X-Active-Barn"] = config._expectedBarn;
  } else if (barn) config.headers["X-Active-Barn"] = barn;
  return config;
});

// Single in-flight refresh promise (deduplicates 401 storms).
let refreshInFlight = null;

const doRefresh = async () => {
  const refresh_token = tokens.getRefresh();
  const identity = currentSessionIdentity;
  if (!refresh_token) throw new Error("no_refresh_token");
  const changedSession = () => tokens.getRefresh() !== refresh_token || currentSessionIdentity !== identity;
  const sessionChangedError = () => {
    const error = new Error("The signed-in session changed during refresh."); error.sessionChanged = true; return error;
  };
  try {
    const { data } = await axios.post(`${API}/auth/refresh`, { refresh_token });
    if (changedSession()) throw sessionChangedError();
    tokens.set({ token: data.token, refresh_token: data.refresh_token });
    return data;
  } catch (error) {
    // A rejection from an older session is no more authoritative than an old
    // successful response: neither may clear a newly signed-in person's work.
    if (changedSession()) throw sessionChangedError();
    throw error;
  }
};

const requestContextIsCurrent = (config) => (!config?._expectedUser || config._expectedUser === currentSessionIdentity?.userId)
  && (!config?._expectedBarn || config._expectedBarn === (activeBarn.get() || currentSessionIdentity?.barnId));
api.interceptors.response.use(
  (r) => { if (!requestContextIsCurrent(r.config)) return Promise.reject(new Error("The response belongs to an earlier session or barn.")); return r; },
  async (error) => {
    const original = error?.config || {};
    const status = error?.response?.status;
    if (!requestContextIsCurrent(original)) return Promise.reject(new Error("The request belongs to an earlier session or barn."));
    // The chosen barn is no longer one this person belongs to (the membership
    // ended): fall back to the home barn rather than fail every request.
    if (status === 403 && error?.response?.data?.detail === "You are not a member of that barn" && activeBarn.get()) {
      await sealRecovery();
      activeBarn.clear();
      if (typeof window !== "undefined") window.location.reload();
      return Promise.reject(error);
    }
    const isAuthEndpoint =
      original.url && (original.url.includes("/auth/login") ||
                       original.url.includes("/auth/refresh") ||
                       original.url.includes("/auth/register"));
    if (status === 401 && !original._retried && !isAuthEndpoint && tokens.getRefresh()) {
      original._retried = true;
      const refreshIdentity = currentSessionIdentity;
      const refreshToken = tokens.getRefresh();
      const sameRefreshSession = () => currentSessionIdentity === refreshIdentity && tokens.getRefresh() === refreshToken;
      try {
        if (!refreshInFlight) refreshInFlight = doRefresh().finally(() => { refreshInFlight = null; });
        await refreshInFlight;
        const token = tokens.getAccess();
        original.headers = { ...(original.headers || {}), Authorization: `Bearer ${token}` };
        return api(original);
      } catch (refreshErr) {
        if (refreshErr.sessionChanged || !sameRefreshSession()) return Promise.reject(refreshErr);
        await sealRecovery();
        if (!sameRefreshSession()) return Promise.reject(refreshErr);
        sessionIdentity.set(null);
        tokens.clear();
        redirectToLoginAfterExpiry();
        return Promise.reject(refreshErr);
      }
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
export const money = (n) => `$${(Number(n) || 0).toLocaleString()}`;

/** Fire-and-forget analytics event. Silently no-ops on failure. */
export const track = (name, props = {}) => {
  api.post("/events", { name, props }).catch(() => {});
};
