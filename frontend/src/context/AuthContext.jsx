import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, tokens, activeBarn, sessionIdentity } from "../lib/api";
import { setWriteQueueContext } from "../lib/writeQueue";
import { requestRecoveryLeave, sealRecovery } from "../lib/recoveryLifecycle";
import { disableNativePush, registerNativePush } from "../native/pushRegistration";
import { configureStoreBilling, logOutStoreBilling } from "../native/storeBilling";
import { EVENTS, resetAnalytics, setRoleContext, track } from "../lib/analytics";

const AuthContext = createContext(null);

// Trusted-device token for the second factor; the server decides whether it still counts.
const DEVICE_KEY = "equine_mfa_device";

export const AuthProvider = ({ children }) => {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);

  // Analytics carries the role type only (never the account id or email).
  useEffect(() => { setRoleContext(user?.role || null); }, [user?.role]);
  useEffect(() => { setWriteQueueContext(user); }, [user]);

  useEffect(() => {
    const access = tokens.getAccess();
    if (!access) { setLoading(false); return; }
    api.get("/auth/me")
      .then((r) => {
        sessionIdentity.set(r.data);
        setUser(r.data);
        // FD-2026-09-11-02: the Capacitor shell registers its push token
        // whenever a session is live; a plain browser is a no-op.
        registerNativePush();
        // FD-2026-09-11-03: the shell identifies the user to RevenueCat
        // (app user id = EquineSync user id) before any purchase.
        configureStoreBilling(r.data?.id);
      })
      .catch(() => tokens.clear())
      .finally(() => setLoading(false));
  }, []);

  const finishSession = useCallback((data) => {
    sessionIdentity.set(data.user);
    tokens.set({ token: data.token, refresh_token: data.refresh_token });
    setUser(data.user);
    registerNativePush();
    configureStoreBilling(data.user?.id);
    return data.user;
  }, []);

  const login = useCallback(async (email, password) => {
    // A remembered device (see verifyMfa) skips the second factor for 30 days.
    track(EVENTS.LOGIN_STARTED);
    let device_token = null;
    try { device_token = localStorage.getItem(DEVICE_KEY); } catch { device_token = null; }
    let data;
    try {
      ({ data } = await api.post("/auth/login", device_token ? { email, password, device_token } : { email, password }));
    } catch (err) {
      track(EVENTS.LOGIN_FAILED, { failure_status: err?.response?.status || 0 });
      throw err;
    }
    // G1 WS-E (ES-FEAT-IDENTITY-004): the account has a second factor; no session yet.
    if (data?.mfa_required) return { mfa_required: true, challenge: data.challenge };
    track(EVENTS.LOGIN_SUCCEEDED);
    return finishSession(data);
  }, [finishSession]);

  const verifyMfa = useCallback(async (challenge, code, rememberDevice = false) => {
    let data;
    try {
      ({ data } = await api.post("/auth/mfa/verify", { challenge, code, remember_device: !!rememberDevice }));
    } catch (err) {
      track(EVENTS.LOGIN_FAILED, { failure_status: err?.response?.status || 0 });
      throw err;
    }
    track(EVENTS.LOGIN_SUCCEEDED);
    try {
      if (data?.device_token) localStorage.setItem(DEVICE_KEY, data.device_token);
    } catch { /* storage unavailable: the code is asked again next time */ }
    return finishSession(data);
  }, [finishSession]);

  const logout = useCallback(() => requestRecoveryLeave(async () => {
    if (!await sealRecovery()) throw new Error("Private recovery needs attention before signing out.");
    sessionIdentity.set(null);
    setWriteQueueContext(null);
    track(EVENTS.LOGOUT_CLICKED);
    const refresh_token = tokens.getRefresh();
    // Disable this device's push tokens before the session ends (no-op on the web).
    await disableNativePush();
    // Forget the RevenueCat user with the session (no-op on the web).
    await logOutStoreBilling();
    if (refresh_token) {
      try {
        await api.post("/auth/logout", { refresh_token });
      } catch (err) {
        console.warn("[auth] logout request failed; clearing local session anyway", err);
      }
    }
    tokens.clear();
    activeBarn.clear();
    // Bound queued writes remain private to their original account/barn and
    // cannot replay until that same authorized context signs in again.
    resetAnalytics();
    setUser(null);
    return true;
  }), []);

  const refreshMe = useCallback(async () => {
    try {
      const { data } = await api.get("/auth/me");
      if (sessionIdentity.get()?.userId && sessionIdentity.get().userId !== data.id) return null;
      sessionIdentity.set(data);
      setUser(data);
      return data;
    } catch {
      return null;
    }
  }, []);

  const setSession = useCallback((newUser) => { sessionIdentity.set(newUser); setUser(newUser); }, []);

  const value = useMemo(
    () => ({ user, login, verifyMfa, logout, loading, setSession, refreshMe }),
    [user, login, verifyMfa, logout, loading, setSession, refreshMe],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export const useAuth = () => useContext(AuthContext);
