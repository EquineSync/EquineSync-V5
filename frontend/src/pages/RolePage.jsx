// A public page for one role (/for/barns and the rest): that role's main
// functions, each shown working in a real capture of a sample barn. Words come
// from lib/roleShowcaseContent.js. A role with no page yet sends the reader to
// the landing page's role switcher, opened on that role; an unknown role goes
// to the top of the landing page.
import React, { useEffect, useLayoutEffect } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import { ArrowRight, Check } from "lucide-react";
import { Logo } from "../components/Logo";
import { ROLES, ROLE_ORDER, ROLE_SAMPLE_NOTE, roleById } from "../lib/roleShowcaseContent";
import { RoleCapture, RoleRow, SyncLine } from "../components/landing/RoleShowcase";

const EYEBROW_DARK = "text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-4";
const EYEBROW_LIGHT = "text-[11px] tracking-[0.28em] uppercase text-equine-navy font-semibold mb-4";

function RoleHeader() {
  return (
    <header
      className="px-5 md:px-12 py-4 md:py-6 flex items-center justify-between gap-3 max-w-7xl mx-auto"
      style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}
    >
      <div className="min-w-0">
        <span className="hidden min-[360px]:block md:hidden">
          <Logo onNavy size={34} wordmarkSize={16} withTagline={false} />
        </span>
        <span className="min-[360px]:hidden">
          <Logo onNavy size={36} withText={false} />
        </span>
        <span className="hidden md:block">
          <Logo onNavy size={44} wordmarkSize={22} withTagline={false} />
        </span>
      </div>
      <nav className="flex items-center gap-3.5 md:gap-6 shrink-0 pl-3 md:pl-0" aria-label="Main">
        <Link to="/#for-your-role" className="hidden lg:inline text-[13px] tracking-wide text-white/70 hover:text-white transition-colors">
          All roles
        </Link>
        <Link to="/#pricing" className="hidden sm:inline text-[13px] tracking-wide text-white/70 hover:text-white transition-colors">
          Pricing
        </Link>
        <Link to="/login" className="text-[12.5px] md:text-[13px] tracking-wide text-white/70 hover:text-white transition-colors whitespace-nowrap">
          Sign in
        </Link>
        <Link
          to="/enroll"
          className="bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-3.5 md:px-5 py-1.5 md:py-2 text-[12.5px] md:text-[13px] tracking-wide font-medium rounded-full whitespace-nowrap"
        >
          Join EquineSync
        </Link>
      </nav>
    </header>
  );
}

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
              className="tap-44 inline-flex items-center rounded-full border border-white/20 px-5 text-[13.5px] tracking-wide text-white/80 hover:text-white hover:border-equine-lavenderSoft/60 transition-colors"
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
    <div className="min-h-screen w-full bg-equine-navyDeep text-white font-sans" data-testid={`role-page-${role.id}`}>
      <RoleHeader />

      <main>
        {/* Lighter at the top, the page's own navy at the foot, so the hero
            runs into the functions below with no seam. */}
        <section className="relative overflow-hidden bg-gradient-to-b from-equine-navy to-equine-navyDeep">
          <div className="max-w-7xl mx-auto px-6 md:px-12 pt-10 pb-16 md:pt-14 md:pb-20">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-12 items-center">
              <div className="lg:col-span-6">
                <div className={EYEBROW_DARK}>{page.eyebrow}</div>
                <h1 className="es-hero text-5xl md:text-6xl leading-[1.04] text-white">
                  {page.title[0]}
                  <em className="es-hero-accent">{page.title[1]}</em>
                  {page.title[2]}
                </h1>
                <p className="mt-7 text-lg leading-relaxed text-white/75 max-w-xl">{page.body}</p>
                <div className="mt-9 flex flex-wrap items-center gap-4">
                  <Link
                    to={role.signup}
                    className="group bg-white text-equine-navyDeep hover:bg-equine-lavenderSoft transition-all px-8 py-4 text-[14px] tracking-wide font-medium rounded-full inline-flex items-center gap-2"
                    data-testid="role-page-join"
                  >
                    {role.join}
                    <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                  </Link>
                  <Link
                    to="/#pricing"
                    className="text-[14px] tracking-wide text-white hover:text-equine-lavenderSoft transition-colors px-6 py-4 rounded-full border border-white/25 hover:border-equine-lavenderSoft/60"
                  >
                    See pricing
                  </Link>
                </div>
              </div>
              <div className="lg:col-span-6">
                <RoleCapture captureKey={page.capture} frame={page.captureFrame || "browser"} caption={page.captureCaption || "Sample barn."} eager />
              </div>
            </div>
          </div>
        </section>

        <section className="border-b border-white/10" data-testid="role-page-functions">
          <div className="max-w-7xl mx-auto px-6 md:px-12 pb-20 md:pb-24">
            <div className="flex items-center gap-4 mb-14">
              <SyncLine className="max-w-[160px]" />
              <p className="text-[13px] tracking-wide text-white/65 shrink-0 max-w-[80%]">{ROLE_SAMPLE_NOTE}</p>
            </div>
            <div className="space-y-20 md:space-y-24">
              {page.rows.map((row) => <RoleRow key={row.id} row={row} />)}
            </div>
          </div>
        </section>

        <section className="border-b border-equine-hairline bg-equine-tertiary text-equine-ink" data-testid="role-page-more">
          <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
            <div className="max-w-3xl mb-12">
              <div className={EYEBROW_LIGHT}>{role.who}</div>
              <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">{page.more.title}</h2>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {page.more.groups.map((group) => (
                <div key={group.title} className="rounded-2xl border border-equine-hairline bg-white p-6">
                  <h3 className="font-display text-xl leading-snug text-equine-ink">{group.title}</h3>
                  <ul className="mt-4 space-y-2.5 text-[14px] leading-relaxed text-equine-inkMuted">
                    {group.points.map((point) => (
                      <li key={point} className="flex items-start gap-2">
                        <Check className="w-3.5 h-3.5 mt-1 text-equine-navy flex-shrink-0" aria-hidden="true" />
                        <span>{point}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="bg-equine-navyDeep">
          <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 items-end">
              <div className="lg:col-span-7">
                <div className={EYEBROW_DARK}>Everyone around the horse</div>
                <h2 className="es-hero text-4xl md:text-5xl text-white">
                  {othersTitle[0]}
                  <em className="es-hero-accent">{othersTitle[1]}</em>
                  {othersTitle[2]}
                </h2>
                <div className="mt-8">
                  <OtherRoles current={role.id} />
                </div>
              </div>
              <div className="lg:col-span-5 lg:text-right">
                <Link
                  to={role.signup}
                  className="group inline-flex items-center gap-2 rounded-full bg-equine-lavenderSoft px-8 py-4 text-[14px] font-medium tracking-wide text-equine-navyDeep hover:bg-white transition-colors"
                >
                  {role.join}
                  <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                </Link>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-white/10 py-10 px-6 md:px-12">
        <div className="max-w-7xl mx-auto mb-8 flex justify-center">
          <Logo onNavy variant="stacked" align="center" size={120} wordmarkSize={30} taglineSize={15} linkTo={null} />
        </div>
        <div className="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-4 text-[12px] tracking-wide text-white/65">
          <div>© EquineSync · Built by horse owners and equestrians for the people and facilities who care for horses</div>
          <div className="flex gap-6">
            <Link to="/" className="hover:text-white transition-colors">Home</Link>
            <Link to="/login" className="hover:text-white transition-colors">Sign in</Link>
            <Link to="/privacy" className="hover:text-white transition-colors">Privacy</Link>
            <Link to="/terms" className="hover:text-white transition-colors">Terms</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
