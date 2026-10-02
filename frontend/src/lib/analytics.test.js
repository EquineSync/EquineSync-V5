import fs from "fs";
import path from "path";
import { EVENTS, hostAllowed, routeTemplate, sanitizeEvent } from "./analytics";

const loadWith = (env) => {
  const saved = { ...process.env };
  Object.assign(process.env, env);
  let mod;
  jest.isolateModules(() => { mod = require("./analytics"); });
  process.env = saved;
  return mod;
};

describe("analytics gates (PostHog directive, 2 Oct 2026)", () => {
  test("production hosts never send", () => {
    ["equine-sync.com", "www.equine-sync.com", "app.equine-sync.com", "api.equine-sync.com", "equine-sync-v5.vercel.app"]
      .forEach((host) => expect(hostAllowed(host)).toBe(false));
  });

  test("development and staging hosts may send", () => {
    ["localhost", "127.0.0.1", "staging.equine-sync.com", "equine-sync-v5-git-main-equine-sync.vercel.app"]
      .forEach((host) => expect(hostAllowed(host)).toBe(true));
  });

  test("off without a key, and off for any environment but development or staging", () => {
    expect(loadWith({ REACT_APP_POSTHOG_KEY: "", REACT_APP_POSTHOG_ENVIRONMENT: "staging" }).analyticsConfigured()).toBe(false);
    expect(loadWith({ REACT_APP_POSTHOG_KEY: "phc_test", REACT_APP_POSTHOG_ENVIRONMENT: "production" }).analyticsConfigured()).toBe(false);
    expect(loadWith({ REACT_APP_POSTHOG_KEY: "phc_test", REACT_APP_POSTHOG_ENVIRONMENT: "" }).analyticsConfigured()).toBe(false);
    // jsdom serves localhost, an allowed development host.
    expect(loadWith({ REACT_APP_POSTHOG_KEY: "phc_test", REACT_APP_POSTHOG_ENVIRONMENT: "staging" }).analyticsConfigured()).toBe(true);
  });

  test("pilot flags read as off while analytics is off", () => {
    const mod = loadWith({ REACT_APP_POSTHOG_KEY: "" });
    expect(mod.pilotFlagEnabled("pilot_anything")).toBe(false);
  });
});

describe("routeTemplate", () => {
  test("record ids become :id", () => {
    expect(routeTemplate("/horses/65f1a2b3c4d5e6f7a8b9c0d1")).toBe("/horses/:id");
    expect(routeTemplate("/owner/horses/3fa85f64-5717-4562-b3fc-2c963f66afa6")).toBe("/owner/horses/:id");
    expect(routeTemplate("/invoices/42")).toBe("/invoices/:id");
  });

  test("query strings and hashes are dropped (one-time tokens live there)", () => {
    expect(routeTemplate("/reset-password?token=abc123secret")).toBe("/reset-password");
    expect(routeTemplate("/accept-invite?token=x#y")).toBe("/accept-invite");
  });

  test("named routes are kept", () => {
    expect(routeTemplate("/role-home/barn-owner")).toBe("/role-home/barn-owner");
    expect(routeTemplate("/dashboard/service-provider")).toBe("/dashboard/service-provider");
    expect(routeTemplate("/")).toBe("/");
  });
});

describe("sanitizeEvent", () => {
  test("events outside the allowlist are dropped", () => {
    ["$autocapture", "$pageview", "$exception", "$identify", "$snapshot", "$rageclick", "horse_saved"].forEach((name) => {
      expect(sanitizeEvent({ event: name, properties: {} })).toBeNull();
    });
  });

  test("only allowlisted properties survive, and URLs become route templates", () => {
    const out = sanitizeEvent({
      event: EVENTS.PAGE_VIEWED,
      properties: {
        route: "/horses/:id",
        $current_url: "http://localhost/reset-password?token=secret",
        $pathname: "/horses/65f1a2b3c4d5e6f7a8b9c0d1",
        $referrer: "https://mail.example.com/?q=owner@example.com",
        $title: "Thunder — EquineSync",
        email: "owner@example.com",
        horse_name: "Thunder",
        $browser: "Chrome",
        $geoip_disable: true,
      },
      $set: { email: "owner@example.com" },
      $set_once: { $initial_referrer: "x" },
    });
    expect(out.properties).toEqual({
      route: "/horses/:id",
      $pathname: "/horses/:id",
      $current_url: "http://localhost/horses/:id",
      $browser: "Chrome",
      $geoip_disable: true,
    });
    expect(out.$set).toBeUndefined();
    expect(out.$set_once).toBeUndefined();
    expect(JSON.stringify(out)).not.toMatch(/secret|example\.com|Thunder/);
  });
});

test("public/index.html carries no analytics snippet", () => {
  const html = fs.readFileSync(path.join(__dirname, "../../public/index.html"), "utf8");
  expect(html).not.toMatch(/posthog|phc_/i);
});
