// The founder's story: why EquineSync exists. Public, and reachable from the
// landing page's header, its founder note and its footer.
//
// Text only for now. The story is about three particular horses, so a stock
// photograph beside it would be read as one of them. Photographs go here when
// the founder supplies their own.
import React, { useEffect } from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { Logo } from "../components/Logo";
import { FOUNDER_STORY, PRINCIPLES } from "../lib/landingContent";

export default function OurStory() {
  useEffect(() => {
    const previous = document.title;
    document.title = "Our story | EquineSync";
    window.scrollTo(0, 0);
    return () => { document.title = previous; };
  }, []);

  const [lead, accent, tail] = FOUNDER_STORY.title;

  return (
    <div className="min-h-screen w-full bg-equine-navyDeep text-white font-sans" data-testid="our-story-page">
      <header
        className="px-5 md:px-12 py-4 md:py-6 flex items-center justify-between gap-3 max-w-7xl mx-auto"
        style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}
      >
        <Logo onNavy size={38} wordmarkSize={20} withTagline={false} />
        <nav className="flex items-center gap-4 md:gap-6 shrink-0">
          <Link to="/" className="text-[13px] tracking-wide text-white/75 hover:text-white transition-colors" data-testid="story-nav-home">
            Home
          </Link>
          <Link to="/login" className="text-[13px] tracking-wide text-white/75 hover:text-white transition-colors whitespace-nowrap" data-testid="story-nav-signin">
            Sign in
          </Link>
          <Link
            to="/enroll"
            className="bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-4 md:px-5 py-2 text-[13px] tracking-wide font-medium rounded-full whitespace-nowrap"
            data-testid="story-nav-join"
          >
            Join EquineSync
          </Link>
        </nav>
      </header>

      <main>
        <section className="bg-gradient-to-br from-equine-navyDeep via-equine-navyDeep to-equine-navy">
          <div className="max-w-3xl mx-auto px-6 md:px-12 pt-14 pb-16 md:pt-20 md:pb-24">
            <div className="text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-6">
              {FOUNDER_STORY.eyebrow}
            </div>
            <h1 className="es-hero text-5xl md:text-6xl leading-[1.06] text-white">
              {lead}<em className="es-hero-accent">{accent}</em>{tail}
            </h1>
            <p className="mt-8 text-lg md:text-xl leading-relaxed text-white/80">{FOUNDER_STORY.intro}</p>
          </div>
        </section>

        <section className="bg-equine-tertiary text-equine-ink">
          <article className="max-w-3xl mx-auto px-6 md:px-12 py-16 md:py-20">
            {FOUNDER_STORY.sections.map((section) => (
              <section key={section.heading} className="mb-12 last:mb-0">
                <h2 className="font-display text-3xl md:text-4xl leading-tight text-equine-ink">{section.heading}</h2>
                {section.paragraphs.map((paragraph) => (
                  <p key={paragraph} className="mt-5 text-[17px] md:text-lg leading-[1.75] text-equine-ink">{paragraph}</p>
                ))}
              </section>
            ))}
          </article>
        </section>

        <section className="bg-equine-navyDeep text-white border-t border-white/10">
          <div className="max-w-5xl mx-auto px-6 md:px-12 py-16 md:py-20">
            <h2 className="es-hero text-4xl md:text-5xl text-white">{FOUNDER_STORY.beliefsHeading}</h2>
            <p className="mt-4 text-[15px] md:text-base text-white/70">{FOUNDER_STORY.beliefsIntro}</p>
            <ol className="mt-10 grid grid-cols-1 md:grid-cols-2 gap-5">
              {PRINCIPLES.map((principle, index) => (
                <li key={principle.id} className="rounded-2xl border border-white/10 bg-white/[0.04] p-7" data-testid={`story-principle-${principle.id}`}>
                  <div className="text-[12px] tracking-[0.2em] text-equine-lavenderSoft font-medium mb-3">0{index + 1}</div>
                  <h3 className="font-display text-2xl leading-snug text-white">{principle.title}</h3>
                  <p className="mt-3 text-[15px] leading-relaxed text-white/70">{principle.body}</p>
                </li>
              ))}
            </ol>
            <p className="mt-12 max-w-3xl text-lg md:text-xl leading-relaxed text-white/85">{FOUNDER_STORY.closing}</p>
            <p className="mt-6 text-[15px] tracking-wide text-equine-lavenderSoft" data-testid="story-signature">{FOUNDER_STORY.signature}</p>
            <div className="mt-10 flex flex-wrap items-center gap-4">
              <Link
                to="/enroll"
                className="group bg-white text-equine-navyDeep hover:bg-equine-lavenderSoft transition-all px-8 py-4 text-[14px] tracking-wide font-medium rounded-full inline-flex items-center gap-2"
                data-testid="story-join-cta"
              >
                Join EquineSync
                <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
              </Link>
              <Link to="/#see-it-work" className="text-[14px] tracking-wide text-white/85 hover:text-white transition-colors px-2 py-4" data-testid="story-see-it-work">
                See how it works →
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-white/10 py-10 px-6 md:px-12">
        <div className="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-4 text-[12px] tracking-wide text-white/65">
          <div>© EquineSync · Built by horse owners and equestrians for the people and facilities who care for horses</div>
          <div className="flex gap-6">
            <Link to="/" className="hover:text-white transition-colors">Home</Link>
            <Link to="/terms" className="hover:text-white transition-colors">Terms</Link>
            <Link to="/privacy" className="hover:text-white transition-colors">Privacy</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
