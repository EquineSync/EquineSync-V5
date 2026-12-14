// "See it for your role": the role switcher on the landing page, and the
// pieces the role pages (/for/<role>) are built from. Words come from
// lib/roleShowcaseContent.js; this file is layout only.
import React, { useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ArrowRight, Check } from "lucide-react";
import { ROLES, ROLE_ORDER } from "../../lib/roleShowcaseContent";
import { BrowserFrame, PhoneFrame } from "./DeviceFrame";
import { ROLE_CAPTURES } from "./roleCaptures";

// The brand's sync line: a rule with a hollow ring at each end, after the
// connectors in the logo's circuit. Decorative only. Built from boxes rather
// than a stretched SVG, so the rings stay round at any width.
export function SyncLine({ className = "" }) {
  const ring = "h-2.5 w-2.5 shrink-0 rounded-full border-[1.5px] border-current";
  return (
    <span
      className={`flex w-full items-center text-equine-lavenderSoft/70 ${className}`}
      aria-hidden="true"
      data-testid="sync-line"
    >
      <span className={ring} />
      <span className="h-px flex-1 bg-current" />
      <span className={ring} />
    </span>
  );
}

// One capture in its frame, with a caption. `frame` is "phone" or "browser".
// `tone` is the ground it sits on: "dark" for the role pages, "light" for the
// landing page (Lilac air, 14 Dec 2026).
export function RoleCapture({ captureKey, frame, caption, eager = false, tone = "dark" }) {
  const capture = ROLE_CAPTURES[captureKey];
  if (!capture) return null;
  const Frame = frame === "phone" ? PhoneFrame : BrowserFrame;
  return (
    <figure className="m-0">
      <Frame {...capture} eager={eager} />
      {caption && (
        <figcaption className={`mt-3 text-center text-sm ${tone === "light" ? "text-equine-charcoal" : "text-white/75"}`}>{caption}</figcaption>
      )}
    </figure>
  );
}

const tabId = (id) => `role-tab-${id}`;
const panelId = (id) => `role-panel-${id}`;

// Tabs, as the WAI-ARIA tabs pattern sets them out: one tab stop for the
// whole list, arrow keys move between roles (wrapping at the ends), Home and
// End jump to the first and last, and a role is shown as soon as its tab has
// focus. Every panel stays in the page, hidden when not chosen, so each tab's
// aria-controls names a real panel; a hidden panel's captures are lazy and
// are not fetched until it is shown.
export function RoleSwitcher() {
  // A link from a role page can name the role to open on (location state).
  const asked = useLocation().state?.role;
  const [active, setActive] = useState(ROLE_ORDER.includes(asked) ? asked : ROLE_ORDER[0]);
  const tabs = useRef({});

  const onKeyDown = (event) => {
    const at = ROLE_ORDER.indexOf(event.currentTarget.dataset.role);
    const last = ROLE_ORDER.length - 1;
    const next = {
      ArrowRight: at === last ? 0 : at + 1,
      ArrowLeft: at === 0 ? last : at - 1,
      Home: 0,
      End: last,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const id = ROLE_ORDER[next];
    setActive(id);
    tabs.current[id]?.focus();
  };

  return (
    <section
      id="for-your-role"
      className="bg-equine-frost text-equine-charcoal scroll-mt-6"
      data-testid="landing-role-switcher"
    >
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className="max-w-3xl mb-10">
          <div className="text-sm tracking-[0.04em] text-equine-deepIce font-semibold mb-4">See it for your role</div>
          <h2 className="es-hero text-4xl md:text-5xl text-equine-charcoal">
            Whatever your part in a horse's care, <em className="es-hero-accent">see it working</em>.
          </h2>
          <p className="mt-5 text-[15px] md:text-base leading-relaxed text-equine-charcoal max-w-2xl">
            Choose who you are to see what EquineSync does for you.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Choose your role"
          className="flex flex-wrap gap-2.5 mb-10"
          data-testid="role-tablist"
        >
          {ROLE_ORDER.map((id) => {
            const selected = id === active;
            return (
              <button
                key={id}
                ref={(node) => { tabs.current[id] = node; }}
                type="button"
                role="tab"
                id={tabId(id)}
                aria-selected={selected}
                aria-controls={panelId(id)}
                tabIndex={selected ? 0 : -1}
                data-role={id}
                onClick={() => setActive(id)}
                onKeyDown={onKeyDown}
                className={`tap-44 rounded-full px-5 text-[15px] font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-deepIce ${
                  selected
                    ? "bg-equine-charcoal text-white"
                    : "border border-equine-field bg-white text-equine-charcoal hover:bg-equine-lilacMist"
                }`}
                data-testid={`role-tab-${id}`}
              >
                {ROLES[id].tab}
              </button>
            );
          })}
        </div>

        {ROLE_ORDER.map((id) => (
          <RolePanel key={id} role={ROLES[id]} hidden={id !== active} />
        ))}
      </div>
    </section>
  );
}

function RolePanel({ role, hidden }) {
  const { switcher } = role;
  const capture = switcher.capture && ROLE_CAPTURES[switcher.capture];
  const phone = switcher.captureFrame === "phone";
  return (
    <div
      role="tabpanel"
      id={panelId(role.id)}
      aria-labelledby={tabId(role.id)}
      tabIndex={0}
      hidden={hidden}
      className="rounded-3xl border border-equine-hairline bg-white p-6 md:p-10 shadow-[0_24px_60px_-44px_rgba(60,50,90,0.5)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-equine-deepIce"
      data-testid={`role-panel-${role.id}`}
    >
      <div className={`grid grid-cols-1 gap-10 items-center ${capture ? "lg:grid-cols-12" : ""}`}>
        <div className={capture ? "lg:col-span-5" : "max-w-3xl"}>
          <div className="text-sm tracking-[0.04em] text-equine-deepIce font-semibold mb-3">For {role.who.toLowerCase()}</div>
          <h3 className="font-display text-3xl md:text-4xl leading-tight text-equine-charcoal">{switcher.title}</h3>
          <ul className="mt-6 space-y-3 text-[15px] text-equine-charcoal">
            {switcher.points.map((point) => (
              <li key={point} className="flex items-start gap-2.5">
                <Check className="w-4 h-4 mt-1 text-equine-deepIce flex-shrink-0" aria-hidden="true" />
                <span>{point}</span>
              </li>
            ))}
          </ul>
          <div className="mt-8 flex flex-wrap items-center gap-3">
            {role.page && (
              <Link
                to={role.path}
                className="group inline-flex items-center gap-2 rounded-full bg-equine-lilac px-6 py-3 text-[15px] font-semibold text-equine-charcoal hover:bg-equine-lavender transition-colors"
                data-testid={`role-page-link-${role.id}`}
              >
                See everything for {role.tab.toLowerCase()}
                <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
              </Link>
            )}
            <Link
              to={role.signup}
              className="rounded-full border-[1.5px] border-equine-charcoal px-6 py-3 text-[15px] font-semibold text-equine-charcoal hover:bg-equine-lilacMist transition-colors"
              data-testid={`role-join-${role.id}`}
            >
              {role.join}
            </Link>
          </div>
        </div>
        {capture && (
          <div className="lg:col-span-7">
            <RoleCapture captureKey={switcher.capture} frame={phone ? "phone" : "browser"} caption="Sample barn." tone="light" />
          </div>
        )}
      </div>
    </div>
  );
}

// Written out in full so Tailwind sees every class.
// "4c" and 10 are centred, for a capture that stands alone in its row; "4c" is a
// tall capture, so it takes half the row until the page is wide enough for a third.
const SPAN = {
  4: "sm:col-span-4",
  "4c": "sm:col-span-6 sm:col-start-4 lg:col-span-4 lg:col-start-5",
  6: "sm:col-span-6",
  8: "sm:col-span-8",
  10: "sm:col-span-10 sm:col-start-2",
  12: "sm:col-span-12",
};

// A function of the product: the words above, its captures beneath at the
// full width of the page (the landing showcase's layout, for the same
// reason: a capture beside its text is too small to read).
export function RoleRow({ row }) {
  return (
    <div data-testid={`role-row-${row.id}`}>
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 lg:gap-12 items-end mb-10">
        <div className="lg:col-span-7">
          <div className="text-sm tracking-[0.04em] text-equine-lavenderSoft font-medium mb-3">{row.eyebrow}</div>
          {/* A section of the role page, so a level-2 heading under the page's h1. */}
          <h2 className="font-display text-3xl md:text-4xl leading-tight text-white">{row.title}</h2>
          <p className="mt-4 text-[15px] md:text-base leading-relaxed text-white/70">{row.body}</p>
        </div>
        <ul className="lg:col-span-5 space-y-2.5 text-[14px] text-white/75">
          {row.points.map((point) => (
            <li key={point} className="flex items-start gap-2.5">
              <Check className="w-4 h-4 mt-0.5 text-equine-lavenderSoft flex-shrink-0" aria-hidden="true" />
              <span>{point}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-12 gap-6 lg:gap-10 items-center">
        {row.captures.map((capture) => (
          <div key={capture.key} className={SPAN[capture.span] || SPAN[8]}>
            <RoleCapture captureKey={capture.key} frame={capture.frame} caption={capture.caption} />
          </div>
        ))}
      </div>
    </div>
  );
}
