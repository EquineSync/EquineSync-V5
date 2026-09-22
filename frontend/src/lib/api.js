import axios from "axios";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND_URL}/api`;

const ACCESS_KEY  = "equine_token";
const REFRESH_KEY = "equine_refresh_token";

export const tokens = {
  getAccess: () => localStorage.getItem(ACCESS_KEY),
  getRefresh: () => localStorage.getItem(REFRESH_KEY),
  set: ({ token, refresh_token }) => {
    if (token) localStorage.setItem(ACCESS_KEY, token);
    if (refresh_token) localStorage.setItem(REFRESH_KEY, refresh_token);
  },
  clear: () => {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
  },
};

export const api = axios.create({ baseURL: API });

api.interceptors.request.use((config) => {
  const token = tokens.getAccess();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

// Single in-flight refresh promise (deduplicates 401 storms).
let refreshInFlight = null;

const doRefresh = async () => {
  const refresh_token = tokens.getRefresh();
  if (!refresh_token) throw new Error("no_refresh_token");
  const { data } = await axios.post(`${API}/auth/refresh`, { refresh_token });
  tokens.set({ token: data.token, refresh_token: data.refresh_token });
  return data;
};

api.interceptors.response.use(
  (r) => r,
  async (error) => {
    const original = error?.config || {};
    const status = error?.response?.status;
    const isAuthEndpoint =
      original.url && (original.url.includes("/auth/login") ||
                       original.url.includes("/auth/refresh") ||
                       original.url.includes("/auth/register"));
    if (status === 401 && !original._retried && !isAuthEndpoint && tokens.getRefresh()) {
      original._retried = true;
      try {
        if (!refreshInFlight) refreshInFlight = doRefresh().finally(() => { refreshInFlight = null; });
        await refreshInFlight;
        const token = tokens.getAccess();
        original.headers = { ...(original.headers || {}), Authorization: `Bearer ${token}` };
        return api(original);
      } catch (refreshErr) {
        tokens.clear();
        if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
          window.location.assign("/login");
        }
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
