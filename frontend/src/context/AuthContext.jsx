import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, tokens, activeBarn, sessionIdentity, SESSION_INVALIDATED_EVENT, resumeLostDeviceClear } from "../lib/api";
import { codeAsked, codeAskedAtSignIn, forgetLostDeviceQuestion, LOST_DEVICE_NOTICE } from "../lib/deviceClear";
import { redirectToLoginAfterExpiry } from "../lib/loginReturn";
import { resetMessageViews } from "../lib/messageViews";
import { setWriteQueueContext } from "../lib/writeQueue";
import { requestRecoveryLeave, sealRecovery } from "../lib/recoveryLifecycle";
import { disableNativePush, registerNativePush } from "../native/pushRegistration";
import { configureStoreBilling, logOutStoreBilling } from "../native/storeBilling";
import { startVoiceSessionSync } from "../native/voiceSession";
import { EVENTS, resetAnalytics, setRoleContext, track } from "../lib/analytics";

const AuthContext = createContext(null);

// Trusted-device token for the second factor; the server decides whether it still counts.
const DEVICE_KEY = "equine_mfa_device";
let identityReadSequence = 0;
// A restored document must ask the server for current identity, never reuse a
// private HTTP-cache entry for the same /auth/me URL from a former account.
const currentIdentityRequest = () => ({
  headers: { "Cache-Control": "no-cache, no-store", Pragma: "no-cache" },
  params: { _session_check: `${Date.now()}-${++identityReadSequence}` },
});

// The person an access token was issued to (its "sub" claim), read without
// verifying it: the server verifies every request. Used only to check that a
// stored token belongs to the person being signed in; null when unreadable.
const accessTokenSubject = (token) => {
  try {
    const part = String(token || "").split(".")[1];
    if (!part) return null;
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const sub = JSON.parse(json)?.sub;
    return typeof sub === "string" && sub ? sub : null;
  } catch {
    return null;
  }
};

export const AuthProvider = ({ children }) => {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const pendingMfa = useRef(null);
  const mounted = useRef(false);
  // The last identity the server confirmed in this tab. Restored only when an
  // identity check gets no answer and this tab's own credentials are unchanged.
  const lastConfirmed = useRef(null);
  // A sign-out in progress must not be undone by the reconnect re-check.
  const signingOut = useRef(false);
  const hiddenVisibility = useRef(null);
  const restoreVisibility = useCallback(() => {
    if (hiddenVisibility.current !== null) {
      document.documentElement.style.visibility = hiddenVisibility.current;
      hiddenVisibility.current = null;
    }
  }, []);

  // Analytics carries the role type only (never the account id or email).
  useEffect(() => { setRoleContext(user?.role || null); }, [user?.role]);
  useEffect(() => { setWriteQueueContext(user); }, [user]);
  // FF-39-R009: a lost-device question this device couldn't get answered is asked again at start (lib/deviceClear.js).
  // (A test that replaces lib/api without it skips the question.)
  useEffect(() => { if (typeof resumeLostDeviceClear === "function") resumeLostDeviceClear().catch(() => {}); }, []);
  useEffect(() => { if (user?.id) lastConfirmed.current = user; }, [user]);
  // Siri voice actions: mirror the session to the iOS Keychain (iOS shell only).
  useEffect(() => startVoiceSessionSync(), []);

  useEffect(() => {
    mounted.current = true;
    let awaitingConnection = false;
    const reconnected = () => {
      if (signingOut.current) return;  // stays armed in case the sign-out does not finish
      awaitingConnection = false; window.removeEventListener("online", reconnected); validate();
    };
    const validate = async (resume = false) => {
      const attempt = ++generation.current;
      const access = tokens.getAccess();
      // Read before validation re-binds them: whom do this tab's credentials belong to?
      const credentialOwner = sessionIdentity.boundUser?.() || null;
      // A new signed-out page has no former private context to validate.
      // Leave its public catalogue and signup reads available immediately.
      if (!access && !resume) { sessionIdentity.set(null); setLoading(false); return; }
      const ticket = sessionIdentity.beginValidation?.();
      const current = () => mounted.current && attempt === generation.current &&
        (ticket ? sessionIdentity.validationCurrent(ticket) : tokens.getAccess() === access);
      // Seal starts while the old editor participants still exist. Its local
      // encrypted-write chain is retained; no draft is submitted or discarded.
      const sealed = resume ? sealRecovery() : Promise.resolve(true);
      if (resume) {
        setWriteQueueContext(null);
        flushSync(() => { setUser(null); setLoading(true); });
        restoreVisibility();
      }
      await sealed;
      if (!current()) return;
      if (!access) { sessionIdentity.set(null); setUser(null); setLoading(false); return; }
      try {
        const { data } = await api.get("/auth/me", currentIdentityRequest());
        if (!current()) return;
        if (awaitingConnection) { awaitingConnection = false; window.removeEventListener("online", reconnected); }
        sessionIdentity.set(data); setUser(data); setLoading(false);
        registerNativePush(); configureStoreBilling(data?.id);
      } catch (err) {
        if (!current()) return;
        // FF-39-R005: only the server's refusal of this session ends it. No
        // answer (offline, timeout), a rate limit or a server fault says nothing
        // about who is signed in: keep the credentials, and queued work waits.
        const status = err?.response?.status;
        // A stale active-barn choice is not a refusal of the session: the
        // interceptor clears the barn and reloads the page.
        const staleBarn = status === 403 && err?.response?.data?.detail === "You are not a member of that barn";
        if (status === 401 || (status === 403 && !staleBarn)) {
          tokens.clear(); sessionIdentity.set(null); setUser(null); setLoading(false);
          return;
        }
        const last = lastConfirmed.current;
        // Owner checked before and after: credentials may have changed while waiting.
        if (last?.id && last.id === credentialOwner && last.id === sessionIdentity.boundUser?.()) { sessionIdentity.set(last); setUser(last); }
        else { sessionIdentity.set(null); setUser(null); }
        setLoading(false);
        // Confirm the session with the server as soon as the connection returns.
        if (!awaitingConnection) { awaitingConnection = true; window.addEventListener("online", reconnected); }
      }
    };
    const resume = () => { validate(true); };
    const pageHide = () => {
      // A cached document must not retain a visible snapshot of its previous
      // account. Do not unmount editors here: pagehide draft-flush listeners
      // still need to enqueue their latest local encrypted input.
      if (hiddenVisibility.current === null) hiddenVisibility.current = document.documentElement.style.visibility;
      document.documentElement.style.visibility = "hidden";
      generation.current += 1;
      sessionIdentity.invalidate?.(false);
      Promise.resolve().then(() => sealRecovery());
    };
    const pageShow = event => { if (event.persisted || hiddenVisibility.current !== null) resume(); };
    // Back/Forward can restore a same-document login/role route without a
    // persisted pageshow or storage event. Clear the prior React identity
    // within the history event before the restored route renders. The
    // recovery provider's capture listener can first stop dirty Back.
    const historyResume = () => { if (tokens.getAccess() || sessionIdentity.get()) resume(); };
    const storage = event => {
      // FF-39-R009: only a lost-device clearing empties the whole store at once (lib/deviceClear.js clearThisDevice).
      // Another tab of this browser cleared what the app kept here, this tab's session with it: this tab clears its own
      // session storage and opens the sign-in page with the reason.
      if (event.key === null && event.storageArea === window.localStorage) {
        try { window.sessionStorage.clear(); } catch { /* storage unavailable */ }
        redirectToLoginAfterExpiry(undefined, { notice: LOST_DEVICE_NOTICE });
        return;
      }
      if (event.key === null || ["equine_token", "equine_refresh_token", "equine_active_barn"].includes(event.key)) resume();
    };
    window.addEventListener("popstate", historyResume);
    window.addEventListener("pagehide", pageHide);
    window.addEventListener("pageshow", pageShow);
    window.addEventListener("storage", storage);
    window.addEventListener(SESSION_INVALIDATED_EVENT || "equine:session-invalidated", resume);
    validate();
    return () => {
      mounted.current = false; generation.current += 1;
      window.removeEventListener("popstate", historyResume);
      window.removeEventListener("pagehide", pageHide);
      window.removeEventListener("pageshow", pageShow);
      window.removeEventListener("storage", storage);
      window.removeEventListener(SESSION_INVALIDATED_EVENT || "equine:session-invalidated", resume);
      window.removeEventListener("online", reconnected);
      restoreVisibility();
    };
  }, [restoreVisibility]);

  const finishSession = useCallback((data) => {
    pendingMfa.current = null;
    generation.current += 1;
    // FF-39-R009: a sign-in ends any lost-device question this device kept (guarded like resumeLostDeviceClear below).
    if (typeof forgetLostDeviceQuestion === "function") forgetLostDeviceQuestion();
    sessionIdentity.set(data.user);
    tokens.set({ token: data.token, refresh_token: data.refresh_token });
    setUser(data.user);
    setLoading(false); restoreVisibility();
    registerNativePush();
    configureStoreBilling(data.user?.id);
    return data.user;
  }, [restoreVisibility]);

  const beginSignIn = useCallback(() => {
    const attempt = ++generation.current;
    const access = tokens.getAccess();
    const refresh = tokens.getRefresh();
    return () => mounted.current && attempt === generation.current &&
      access === tokens.getAccess() && refresh === tokens.getRefresh();
  }, []);

  const firstFactor = useCallback(async (path, credentials, signal) => {
    pendingMfa.current = null;
    // FF-39-R009: a lost-device question this device kept is answered before anyone signs in on it, so a yes clears
    // what the earlier session left, never the next person's work. On a sign-in page a yes only clears; the sign-in
    // then goes on (lib/deviceClear.js, lib/loginReturn.js). The attempt is taken before that wait, so a session
    // confirmed during it (here or in another tab) stops this one, whatever the answer.
    const before = beginSignIn();
    if (typeof resumeLostDeviceClear === "function") await resumeLostDeviceClear().catch(() => false);
    if (!before()) {
      throw new Error("The sign-in session changed. Continue with the current account.");
    }
    const current = before;
    // A remembered device (see verifyMfa) skips the second factor for 30 days, unless "Sign In Again" asked for the
    // code (FF-39-R009: reporting a device lost needs a sign-in that used it).
    track(EVENTS.LOGIN_STARTED);
    const askCode = typeof codeAskedAtSignIn === "function" && codeAskedAtSignIn();
    let device_token = null;
    try { device_token = askCode ? null : localStorage.getItem(DEVICE_KEY); } catch { device_token = null; }
    let data;
    try {
      const body = device_token ? { ...credentials, device_token } : credentials;
      ({ data } = signal ? await api.post(path, body, { signal }) : await api.post(path, body));
      if (askCode) codeAsked();
    } catch (err) {
      track(EVENTS.LOGIN_FAILED, { failure_status: err?.response?.status || 0 });
      throw err;
    }
    if (signal?.aborted || !current()) {
      throw new Error("The sign-in session changed. Continue with the current account.");
    }
    // G1 WS-E (ES-FEAT-IDENTITY-004): the account has a second factor; no session yet.
    if (data?.mfa_required) {
      pendingMfa.current = { challenge: data.challenge, current };
      // can_remember_device passes through only when the server sends it; an older server sends none.
      return { mfa_required: true, challenge: data.challenge,
        ...(typeof data.can_remember_device === "boolean" ? { can_remember_device: data.can_remember_device } : {}) };
    }
    track(EVENTS.LOGIN_SUCCEEDED);
    return finishSession(data);
  }, [beginSignIn, finishSession]);

  const login = useCallback((email, password) => firstFactor("/auth/login", { email, password }), [firstFactor]);
  const loginWithGoogle = useCallback((credential, nonce, signal) => firstFactor("/auth/google/login", { credential, nonce }, signal), [firstFactor]);

  const verifyMfa = useCallback(async (challenge, code, rememberDevice = false) => {
    // The challenge belongs to the first factor and to the credentials present
    // when the server issued it, including before a cross-tab storage event.
    if (pendingMfa.current?.challenge !== challenge || !pendingMfa.current?.current()) {
      throw new Error("The sign-in session changed. Continue with the current account.");
    }
    const current = beginSignIn();
    pendingMfa.current = { challenge, current };
    let data;
    try {
      ({ data } = await api.post("/auth/mfa/verify", { challenge, code, remember_device: !!rememberDevice }));
    } catch (err) {
      track(EVENTS.LOGIN_FAILED, { failure_status: err?.response?.status || 0 });
      throw err;
    }
    if (!current()) throw new Error("The sign-in session changed. Continue with the current account.");
    track(EVENTS.LOGIN_SUCCEEDED);
    try {
      if (data?.device_token) localStorage.setItem(DEVICE_KEY, data.device_token);
    } catch { /* storage unavailable: the code is asked again next time */ }
    return finishSession(data);
  }, [beginSignIn, finishSession]);

  const logout = useCallback(() => requestRecoveryLeave(async () => {
    signingOut.current = true;
    try {
    const attempt = generation.current;
    let access = tokens.getAccess();
    let refresh_token = tokens.getRefresh();
    const actor = sessionIdentity.get()?.userId;
    const current = () => mounted.current && generation.current === attempt && tokens.getAccess() === access && tokens.getRefresh() === refresh_token;
    if (!await sealRecovery()) throw new Error("Private recovery needs attention before signing out.");
    if (!current()) return false;
    // Queued field writes stop first, so none leaves during sign-out.
    setWriteQueueContext(null);
    track(EVENTS.LOGOUT_CLICKED);
    // Disable this device's push tokens before the session ends (no-op on the
    // web), while the identity is still confirmed: once it is cleared, the
    // request barrier refuses the call and the device keeps notifications.
    await disableNativePush();
    // A token refresh this tab made during the disable (an expired access
    // token), or a same-person refreshMe, is still this sign-out: same
    // generation, same confirmed person, credentials this tab confirmed. Carry
    // the rotated tokens on, so the live refresh token is the one revoked;
    // anything else (another tab, a page hide, a new sign-in) abandons it.
    if (mounted.current && generation.current === attempt && actor && sessionIdentity.get()?.userId === actor &&
        sessionIdentity.credentialsCurrent?.()) {
      access = tokens.getAccess(); refresh_token = tokens.getRefresh();
    }
    if (!current()) return false;
    sessionIdentity.set(null);
    // Forget the RevenueCat user with the session (no-op on the web).
    await logOutStoreBilling();
    if (!current()) return false;
    if (refresh_token) {
      try {
        await api.post("/auth/logout", { refresh_token });
      } catch (err) {
        console.warn("[auth] logout request failed; clearing local session anyway", err);
      }
    }
    if (!current()) return false;
    generation.current += 1;
    tokens.clear();
    activeBarn.clear();
    // Bound queued writes remain private to their original account/barn and
    // cannot replay until that same authorized context signs in again.
    resetAnalytics();
    lastConfirmed.current = null;
    setUser(null);
    return true;
    } finally { signingOut.current = false; }
  }), []);

  const refreshMe = useCallback(async () => {
    const attempt = generation.current;
    const version = sessionIdentity.version?.();
    const actor = sessionIdentity.get()?.userId;
    try {
      const { data } = await api.get("/auth/me", currentIdentityRequest());
      if (!mounted.current || attempt !== generation.current || version !== sessionIdentity.version?.() ||
          (sessionIdentity.credentialsCurrent && !sessionIdentity.credentialsCurrent()) ||
          !actor || actor !== data.id || sessionIdentity.get()?.userId !== actor) return null;
      sessionIdentity.set(data);
      setUser(data);
      // The account was read again (a payment, an adult date of birth, a profile change): what the menu remembered of
      // its Messages views is cleared and asked again (the lead, #1990 comment 7695930712).
      resetMessageViews();
      return data;
    } catch {
      return null;
    }
  }, []);

  const setSession = useCallback((newUser) => {
    generation.current += 1;
    // FF-39-R009: sign-up and invite acceptance are sign-ins too: they end any lost-device question kept here.
    if (typeof forgetLostDeviceQuestion === "function") forgetLostDeviceQuestion();
    sessionIdentity.set(newUser); setUser(newUser); setLoading(false); restoreVisibility();
    // Signup and invite acceptance sign the person in here, as finishSession
    // does for sign-in: the user and the tokens come from one server response,
    // and the caller stores the tokens first. Register this device's push and
    // billing identity only when the stored access token was issued to this
    // person; a leftover or missing token registers nothing.
    if (newUser?.id && accessTokenSubject(tokens.getAccess()) === newUser.id) {
      registerNativePush(); configureStoreBilling(newUser.id);
    }
  }, [restoreVisibility]);

  const value = useMemo(
    () => ({ user, login, loginWithGoogle, verifyMfa, logout, loading, setSession, refreshMe }),
    [user, login, loginWithGoogle, verifyMfa, logout, loading, setSession, refreshMe],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export const useAuth = () => useContext(AuthContext);
