import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, tokens } from "../lib/api";
import { disableNativePush, registerNativePush } from "../native/pushRegistration";

const AuthContext = createContext(null);

export const AuthProvider = ({ children }) => {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const access = tokens.getAccess();
    if (!access) { setLoading(false); return; }
    api.get("/auth/me")
      .then((r) => {
        setUser(r.data);
        // FD-2026-09-11-02: the Capacitor shell registers its push token
        // whenever a session is live; a plain browser is a no-op.
        registerNativePush();
      })
      .catch(() => tokens.clear())
      .finally(() => setLoading(false));
  }, []);

  const login = useCallback(async (email, password) => {
    const { data } = await api.post("/auth/login", { email, password });
    tokens.set({ token: data.token, refresh_token: data.refresh_token });
    setUser(data.user);
    registerNativePush();
    return data.user;
  }, []);

  const logout = useCallback(async () => {
    const refresh_token = tokens.getRefresh();
    // Disable this device's push tokens before the session ends (no-op on the web).
    await disableNativePush();
    if (refresh_token) {
      try {
        await api.post("/auth/logout", { refresh_token });
      } catch (err) {
        console.warn("[auth] logout request failed; clearing local session anyway", err);
      }
    }
    tokens.clear();
    setUser(null);
  }, []);

  const refreshMe = useCallback(async () => {
    try {
      const { data } = await api.get("/auth/me");
      setUser(data);
      return data;
    } catch {
      return null;
    }
  }, []);

  const setSession = useCallback((newUser) => setUser(newUser), []);

  const value = useMemo(
    () => ({ user, login, logout, loading, setSession, refreshMe }),
    [user, login, logout, loading, setSession, refreshMe],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export const useAuth = () => useContext(AuthContext);
