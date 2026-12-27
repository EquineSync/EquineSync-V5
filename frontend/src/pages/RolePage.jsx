// A public page for one role (/for/barns and the rest): that role's main
// functions, each shown working in a real capture of a sample barn. Words come
// from lib/roleShowcaseContent.js. A role with no page yet sends the reader to
// the landing page's role switcher, opened on that role; an unknown role goes
// to the top of the landing page.
//
// Lilac air, like the rest of the public site (founder, 14 Dec 2026, and 20 Dec
// 2026 for these pages): the site's own header and footer, a lavender-to-frost
// opening band, light sections, and charcoal words on every lilac or lavender
// ground. No navy blocks.
import React, { useEffect, useLayoutEffect } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import { ArrowRight, Check } from "lucide-react";
import { ROLES, ROLE_ORDER, roleById } from "../lib/roleShowcaseContent";
import { RoleCapture, RoleRow, SyncLine } from "../components/landing/RoleShowcase";
import { BUTTON_OUTLINE, BUTTON_PRIMARY } from "../lib/siteButtons";
import { SiteFooter, SiteHeader } from "./Landing";

const EYEBROW = "text-sm tracking-[0.04em] text-equine-charcoal font-semibold mb-4";

const SWITCHER = { pathname: "/", hash: "#for-your-role" };

// The other roles, each linked to its own /for/<role> address. A role with no
// page yet redirects from there to the landing page's switcher, opened on that
// role, so the link works the same when it is opened in a new tab or copied.
function OtherRoles({ current }) {
  const others = ROLE_ORDER.filter((id) => id !== current);
  return (
    <ul className="flex flex-wrap gap-2.5" data-testid="role-page-other-roles">
      {others.map((id) => {
        const role = ROLES[id];
        return (
          <li key={id}>
            <Link
              to={role.path}
              className="tap-44 inline-flex items-center rounded-full border border-equine-field bg-white px-5 text-base font-medium text-equine-charcoal hover:bg-equine-lilacMist transition-colors"
            >
              {role.who}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

export default function RolePage() {
  const { role: roleId } = useParams();
  const role = roleById(roleId);

  // Before paint, so the page never shows at the previous page's scroll.
  useLayoutEffect(() => {
    window.scrollTo?.(0, 0);
  }, [roleId]);

  useEffect(() => {
    if (!role?.page) return undefined;
    const before = document.title;
    document.title = `EquineSync for ${role.who.toLowerCase()}`;
    return () => { document.title = before; };
  }, [role]);

  if (!role) return <Navigate to="/" replace />;
  if (!role.page) return <Navigate to={SWITCHER} state={{ role: role.id }} replace />;
  const { page } = role;
  // A page that names no closing headline gets the general one.
  const othersTitle = page.othersTitle || ["Everyone who cares for a horse ", "sees their part", "."];

  return (
    <div className="es-light min-h-screen w-full bg-equine-frost text-equine-ink font-sans" data-testid={`role-page-${role.id}`}>
      <SiteHeader />

      <main>
        {/* The other pages' opening band (PageIntro), with the role's capture beside the words. */}
        <section className="bg-gradient-to-b from-equine-lavender via-equine-lilacMist to-equine-frost">
          <div className="max-w-7xl mx-auto px-6 md:px-12 pt-12 md:pt-16 pb-16 md:pb-20">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-12 items-center">
              <div className="lg:col-span-6">
                <div className={EYEBROW}>{page.eyebrow}</div>
                <h1 className="es-hero text-5xl md:text-6xl leading-[1.04] text-equine-charcoal">
                  {page.title[0]}
                  <em className="es-hero-accent">{page.title[1]}</em>
                  {page.title[2]}
                </h1>
                <p className="mt-7 text-lg leading-relaxed text-equine-charcoal max-w-xl">{page.body}</p>
                <div className="mt-9 flex flex-wrap items-center gap-4">
                  <Link to={role.signup} className={`${BUTTON_PRIMARY} px-8 py-4 text-base`} data-testid="role-page-join">
                    {role.join}
                    <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                  </Link>
                  <Link to="/pricing" className={`${BUTTON_OUTLINE} px-6 py-4 text-base`}>
                    See pricing
                  </Link>
                </div>
              </div>
              <div className="lg:col-span-6">
                <RoleCapture captureKey={page.capture} frame={page.captureFrame || "browser"} caption={page.captureCaption} eager />
              </div>
            </div>
          </div>
        </section>

        <section className="bg-equine-frost border-b border-equine-hairline" data-testid="role-page-functions">
          <div className="max-w-7xl mx-auto px-6 md:px-12 pb-20 md:pb-24">
            <div className="flex items-center gap-4 mb-14">
              <SyncLine className="max-w-[160px]" />
            </div>
            <div className="space-y-20 md:space-y-24">
              {page.rows.map((row) => <RoleRow key={row.id} row={row} />)}
            </div>
          </div>
        </section>

        <section className="border-b border-equine-hairline bg-equine-lilacMist text-equine-charcoal" data-testid="role-page-more">
          <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
            <div className="max-w-3xl mb-12">
              <div className={EYEBROW}>{role.who}</div>
              <h2 className="es-hero text-4xl md:text-5xl text-equine-charcoal">{page.more.title}</h2>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {page.more.groups.map((group) => (
                <div key={group.title} className="rounded-2xl border border-equine-hairline bg-white p-6">
                  <h3 className="font-display text-xl leading-snug text-equine-charcoal">{group.title}</h3>
                  <ul className="mt-4 space-y-2.5 text-base leading-relaxed text-equine-charcoal">
                    {group.points.map((point) => (
                      <li key={point} className="flex items-start gap-2">
                        <Check className="w-3.5 h-3.5 mt-1 text-equine-deepIce flex-shrink-0" aria-hidden="true" />
                        <span>{point}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="bg-equine-frost text-equine-charcoal">
          <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 items-end">
              <div className="lg:col-span-7">
                <div className={EYEBROW}>Everyone around the horse</div>
                <h2 className="es-hero text-4xl md:text-5xl text-equine-charcoal">
                  {othersTitle[0]}
                  <em className="es-hero-accent">{othersTitle[1]}</em>
                  {othersTitle[2]}
                </h2>
                <div className="mt-8">
                  <OtherRoles current={role.id} />
                </div>
              </div>
              <div className="lg:col-span-5 lg:text-right">
                <Link to={role.signup} className={`${BUTTON_PRIMARY} px-8 py-4 text-base`}>
                  {role.join}
                  <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                </Link>
              </div>
            </div>
          </div>
        </section>
      </main>

      <SiteFooter />
    </div>
  );
}
