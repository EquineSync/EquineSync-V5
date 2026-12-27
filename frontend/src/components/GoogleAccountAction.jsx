import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, sessionIdentity, tokens } from "../lib/api";
import { isNativeShell, nativePlatform } from "../lib/nativeShell";
import { signInWithGoogleOnIOS } from "../native/googleAccountSignIn";
import { loadGoogleIdentity } from "../lib/googleIdentity";
import StepUpDialog from "../pages/admin/StepUpDialog";
import { privilegedSessionCode, signInAgainText } from "../lib/privilegedSession";
import iosButton from "../assets/brand/google-sign-in-ios.png";
import webButton from "../assets/brand/google-sign-in-web.png";
import { Card } from "./Primitives";
import { PasswordInput } from "./PasswordInput";

// A chooser belongs to one challenge and one mounted account or login form.
// The provider may call back after the chooser, page or account has changed.
export default function GoogleAccountAction({ accountId, onCredential }) {
  const [settings, setSettings] = useState(null);
  const [password, setPassword] = useState("");
  const [phase, setPhase] = useState("idle");
  const [stepUp, setStepUp] = useState(null);
  const [error, setError] = useState("");
  const host = useRef(null);
  const active = useRef(null);
  const platform = nativePlatform();
  // The low-level bridges can be present before Capacitor reports its platform.
  const embedded = isNativeShell() || window.androidBridge || window.webkit?.messageHandlers?.bridge;
  const supported = platform === "ios" ? isNativeShell() : platform === "web" && !embedded;

  useLayoutEffect(() => () => { active.current = null; }, [accountId]);
  useEffect(() => {
    if (!accountId && !supported) return;
    let current = true;
    async function load() {
      try {
        const [config, status] = await Promise.all([
          supported ? api.get("/auth/google/config").catch(() => null) : null,
          accountId ? api.get("/auth/google/link", {
            _expectedUser: accountId, _expectedSessionVersion: sessionIdentity.version(),
          }) : null,
        ]);
        if (current && (!accountId || typeof status?.data?.linked === "boolean")) {
          setSettings({ clientId: config?.data?.client_id, linked: status?.data?.linked === true });
        }
      } catch { /* Password sign-in remains available if Google is unavailable. */ }
    }
    load();
    return () => { current = false; };
  }, [accountId, supported]);

  if (!settings?.linked && !(supported && settings?.clientId)) return null;

  const reset = () => {
    active.current = null;
    host.current?.replaceChildren();
    setPhase("idle");
  };
  const start = async () => {
    if (active.current || (accountId && !password)) return;
    const version = sessionIdentity.version();
    const previousAccess = tokens.getAccess();
    const request = accountId && {
      _expectedUser: accountId, _expectedSessionVersion: version,
    };
    const attempt = {};
    active.current = attempt;
    const current = () => active.current === attempt && version === sessionIdentity.version() && (
      accountId ? sessionIdentity.get()?.userId === accountId && sessionIdentity.credentialsCurrent()
        : tokens.getAccess() === previousAccess && !sessionIdentity.get()?.userId
    );
    const fail = (err) => {
      if (active.current !== attempt) return;
      if (current() && err?.code !== "canceled") {
        const code = privilegedSessionCode(err);
        if (accountId && code === "step_up_required") setStepUp(request);
        else setError(signInAgainText(code, accountId
          ? "The change to Google sign-in could not be confirmed. Check your EquineSync password and try again."
          : "Google sign-in could not be completed. Try again or sign in with your EquineSync password."));
      }
      reset();
    };
    setError("");
    setPhase(settings.linked ? "submitting" : "preparing");
    setPassword("");
    try {
      if (settings.linked) {
        await api.post("/auth/google/unlink", { password }, request);
        if (current()) setSettings({ ...settings, linked: false });
        if (active.current === attempt) reset();
        return;
      }
      const { data } = accountId
        ? await api.post("/auth/google/link/challenge", { password }, request)
        : await api.post("/auth/google/challenge", {});
      if (!current()) { if (active.current === attempt) reset(); return; }
      if (!data?.nonce || data.client_id !== settings.clientId) throw new Error();
      let received = false;
      const complete = async (credential) => {
        if (!current() || received) return;
        received = true;
        try {
          if (typeof credential !== "string" || !credential) throw new Error();
          setPhase("submitting");
          if (accountId) {
            await api.post("/auth/google/link", { credential, nonce: data.nonce }, request);
            if (current()) setSettings({ ...settings, linked: true });
          } else {
            await onCredential(credential, data.nonce);
          }
          if (active.current === attempt) reset();
        } catch (err) { fail(err); }
      };
      if (platform === "ios") {
        await complete(await signInWithGoogleOnIOS({ clientId: data.client_id, nonce: data.nonce }));
      } else {
        const gis = await loadGoogleIdentity();
        if (!current()) { if (active.current === attempt) reset(); return; }
        gis.initialize({
          client_id: data.client_id, nonce: data.nonce, auto_select: false,
          callback: response => complete(response?.credential),
        });
        setPhase("choosing");
        gis.renderButton(host.current, { type: "standard", theme: "outline", size: "large", text: "continue_with" });
      }
    } catch (err) { fail(err); }
  };

  const controls = <>
    {accountId && phase === "idle" && <div className="block text-sm">
      <label htmlFor="google-current-password" className="block mb-1">Current EquineSync password</label>
      <PasswordInput id="google-current-password" className="input-field" autoComplete="current-password" value={password}
        onChange={event => setPassword(event.target.value)} />
    </div>}
    {phase === "idle" && <button type="button" className={accountId ? "btn-secondary disabled:opacity-60" : "rounded-full focus-visible:outline focus-visible:outline-offset-2"}
      disabled={Boolean(accountId && !password)} onClick={start}>
      {accountId ? (settings.linked ? "Unlink Google account" : "Link Google account") :
        <img src={platform === "ios" ? iosButton : webButton} height={platform === "ios" ? 44 : 40}
          className={platform === "ios" ? "h-11 w-auto" : "h-10 w-auto"} alt="Sign in with Google" />}
    </button>}
    <div data-sentry-block ref={host} hidden={phase === "submitting"} />
    {phase === "preparing" && <p role="status">Opening Google sign-in…</p>}
    {phase === "submitting" && <p role="status">Confirming Google sign-in…</p>}
    {(phase === "choosing" || phase === "preparing") &&
      <button type="button" className="underline" onClick={reset}>Cancel</button>}
    {error && <p role="alert">{error}</p>}
    {stepUp && <StepUpDialog requestConfig={stepUp} onClose={() => setStepUp(null)} />}
  </>;
  if (!accountId) return <div className="mt-5 space-y-3 text-sm text-equine-inkMuted">
    {controls}
    <p>To link Google for the first time, sign in with your EquineSync password and open Account.</p>
  </div>;
  return <Card className="mt-6">
    <h2 className="font-display text-2xl">Google sign-in</h2>
    <p className="mt-2 text-sm text-equine-inkMuted" role="status">{settings.linked
      ? "A Google account is linked. You can also sign in with your EquineSync password."
      : "Link a Google account to use it when signing in to EquineSync."}</p>
    <div className="mt-4 space-y-3">{controls}</div>
  </Card>;
}
