// The body of the public landing page: what the company stands for, the
// product working, everything it covers, how it differs, and why it exists.
// Words come from lib/landingContent.js; this file is layout only.
import React from "react";
import { Link } from "react-router-dom";
import { ArrowRight, BookOpen, Check, Eye, HeartHandshake, WifiOff, X } from "lucide-react";
import {
  DIFFERENCES, FEATURE_GROUPS, FOUNDER_TEASER, PRINCIPLES, SHOWCASE_NOTE,
} from "../../lib/landingContent";
import { BrowserFrame, PhoneFrame } from "./DeviceFrame";
import heroJpg from "../../assets/landing/hero.jpg";
import heroWebp from "../../assets/landing/hero.webp";
import barnUpdateClip from "../../assets/landing/product/barn-update.webp";
import barnUpdateStill from "../../assets/landing/product/barn-update-still.jpg";
import barnUpdateStillWebp from "../../assets/landing/product/barn-update-still.webp";
import ownerUpdatesClip from "../../assets/landing/product/owner-updates.webp";
import ownerUpdatesStill from "../../assets/landing/product/owner-updates-still.jpg";
import ownerUpdatesStillWebp from "../../assets/landing/product/owner-updates-still.webp";
import barnBroadcastClip from "../../assets/landing/product/barn-broadcast.webp";
import barnBroadcastStill from "../../assets/landing/product/barn-broadcast-still.jpg";
import barnBroadcastStillWebp from "../../assets/landing/product/barn-broadcast-still.webp";
import ownerBroadcastStill from "../../assets/landing/product/owner-broadcast-still.jpg";
import ownerBroadcastStillWebp from "../../assets/landing/product/owner-broadcast-still.webp";

const PRINCIPLE_ICONS = { horse_first: HeartHandshake, same_record: Eye, story_intact: BookOpen, barn_life: WifiOff };

const EYEBROW_DARK = "text-[11px] tracking-[0.28em] uppercase text-equine-lavenderSoft font-medium mb-4";
const EYEBROW_LIGHT = "text-[11px] tracking-[0.28em] uppercase text-equine-navy font-semibold mb-4";

export function LandingPrinciples() {
  return (
    <section className="border-b border-equine-hairline bg-equine-tertiary text-equine-ink" data-testid="landing-principles">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-14 items-end mb-12">
          <div className="lg:col-span-7">
            <div className={EYEBROW_LIGHT}>What we stand for</div>
            <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">
              More openness between the people who own horses and the people who care for them.
            </h2>
            <p className="mt-5 text-base md:text-lg leading-relaxed text-equine-inkMuted max-w-2xl">
              That is the goal of EquineSync. A horse's care passes through many hands: an owner, a barn, a trainer, a vet, a farrier. Four principles decide how the product treats all of them.
            </p>
          </div>
          {/* A photograph with no words on it, so it needs no scrim and no
              contrast budget. Decorative: the heading carries the meaning. */}
          <div className="lg:col-span-5">
            <picture className="contents">
              <source srcSet={heroWebp} type="image/webp" />
              <img src={heroJpg} alt="" loading="lazy" decoding="async" className="w-full h-56 md:h-64 object-cover rounded-2xl" />
            </picture>
          </div>
        </div>
        <ol className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {PRINCIPLES.map((principle, index) => {
            const Icon = PRINCIPLE_ICONS[principle.id];
            return (
              <li
                key={principle.id}
                className="rounded-2xl border border-equine-hairline bg-white p-7 md:p-8 shadow-[0_18px_55px_-42px_rgba(35,39,52,0.65)]"
                data-testid={`landing-principle-${principle.id}`}
              >
                <div className="flex items-center gap-3 mb-4">
                  <Icon className="w-5 h-5 text-equine-navy" strokeWidth={1.6} aria-hidden="true" />
                  <span className="text-[12px] tracking-[0.2em] text-equine-inkMuted font-medium">0{index + 1}</span>
                </div>
                <h3 className="font-display text-2xl md:text-[1.7rem] leading-snug text-equine-ink">{principle.title}</h3>
                <p className="mt-3 text-[15px] leading-relaxed text-equine-inkMuted">{principle.body}</p>
              </li>
            );
          })}
        </ol>
      </div>
    </section>
  );
}

// Words above, captures beneath at the full width of the page. A capture
// beside its text was tried first and left the browser frame at about half
// size, where the words inside the product were too small to read.
function ShowcaseRow({ eyebrow, title, body, points, children }) {
  return (
    <div>
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 lg:gap-12 items-end mb-10">
        <div className="lg:col-span-7">
          <div className="text-[12px] tracking-[0.2em] uppercase text-equine-lavenderSoft font-medium mb-3">{eyebrow}</div>
          <h3 className="font-display text-3xl md:text-4xl leading-tight text-white">{title}</h3>
          <p className="mt-4 text-[15px] md:text-base leading-relaxed text-white/70">{body}</p>
        </div>
        <ul className="lg:col-span-5 space-y-2.5 text-[14px] text-white/75">
          {points.map((point) => (
            <li key={point} className="flex items-start gap-2.5">
              <Check className="w-4 h-4 mt-0.5 text-equine-lavenderSoft flex-shrink-0" aria-hidden="true" />
              <span>{point}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-12 gap-6 lg:gap-10 items-center">{children}</div>
    </div>
  );
}

const Caption = ({ children }) => (
  <figcaption className="mt-3 text-center text-[12.5px] tracking-wide text-white/65">{children}</figcaption>
);

export function LandingShowcase() {
  return (
    <section id="see-it-work" className="border-b border-white/10 bg-equine-navyDeep text-white scroll-mt-6" data-testid="landing-showcase">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className="max-w-3xl mb-14">
          <div className={EYEBROW_DARK}>See it work</div>
          <h2 className="es-hero text-4xl md:text-5xl text-white">
            Written once in the barn. <em className="es-hero-accent">Read by everyone</em> who should know.
          </h2>
          <p className="mt-5 text-[15px] md:text-base leading-relaxed text-white/70 max-w-2xl">{SHOWCASE_NOTE}</p>
        </div>

        <div className="space-y-20 md:space-y-24">
          <ShowcaseRow
            eyebrow="Owner updates"
            title="The barn writes it. The owner reads it."
            body="A manager writes a note on a horse and publishes it. It appears in that owner's portal, beside the horse it is about, with nothing retyped and nothing lost in a text thread."
            points={[
              "Drafts stay private until they are published",
              "Sensitive updates go through review before they are sent",
              "The owner sees only their own horses",
            ]}
          >
            <figure className="sm:col-span-8">
              <BrowserFrame clip={barnUpdateClip} still={barnUpdateStill} stillWebp={barnUpdateStillWebp}
                label="a barn publishing an update"
                alt="A barn manager types an update about a horse named Juniper, saves it as a draft and publishes it to the owner." />
              <Caption>At the barn: the manager publishes an update</Caption>
            </figure>
            <figure className="sm:col-span-4">
              <PhoneFrame clip={ownerUpdatesClip} still={ownerUpdatesStill} stillWebp={ownerUpdatesStillWebp}
                label="an owner reading updates"
                alt="The owner's phone, scrolling to a list of updates from the barn about her horses Juniper and Atlas." />
              <Caption>On the owner's phone</Caption>
            </figure>
          </ShowcaseRow>

          <ShowcaseRow
            eyebrow="Barn-wide updates"
            title="One message to the whole barn."
            body="Before a broadcast goes out, the barn sees exactly who will receive it. Replies come back as private conversations, so an arena closure does not turn into a group chat."
            points={[
              "The audience is reviewed every time, by name",
              "A minor is reached through their guardian",
              "Delivered and read counts, so nobody has to ask twice",
            ]}
          >
            <figure className="sm:col-span-4 sm:order-1">
              <PhoneFrame still={ownerBroadcastStill} stillWebp={ownerBroadcastStillWebp}
                alt="The owner's phone showing a message from the barn: the outdoor arena is closed on Thursday morning, with a box to reply privately." />
              <Caption>On every client's phone</Caption>
            </figure>
            <figure className="sm:col-span-8 sm:order-2">
              <BrowserFrame clip={barnBroadcastClip} still={barnBroadcastStill} stillWebp={barnBroadcastStillWebp} aspect="944 / 780"
                label="a barn sending a broadcast"
                alt="A barn manager reviews the two people who will receive a broadcast, types that the outdoor arena is closed on Thursday morning, and sends it." />
              <Caption>At the barn: review the audience, then send</Caption>
            </figure>
          </ShowcaseRow>
        </div>
      </div>
    </section>
  );
}

export function LandingFeatures() {
  return (
    <section id="features" className="border-b border-equine-hairline bg-equine-tertiary text-equine-ink scroll-mt-6" data-testid="landing-features">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className="max-w-3xl mb-12">
          <div className={EYEBROW_LIGHT}>What you get</div>
          <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">One platform for the work around every horse.</h2>
          <p className="mt-5 text-[15px] md:text-base leading-relaxed text-equine-inkMuted max-w-2xl">
            On the web, on iPhone and on Android. Each person sees the part that is theirs: an owner their horses, a groom today's work, a vet the horses they have been granted.
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4">
          {FEATURE_GROUPS.map((group) => (
            <div key={group.id} className="rounded-2xl border border-equine-hairline bg-white p-6" data-testid={`landing-feature-${group.id}`}>
              <h3 className="font-display text-xl leading-snug text-equine-ink">{group.title}</h3>
              <ul className="mt-4 space-y-2.5 text-[13.5px] leading-relaxed text-equine-inkMuted">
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
  );
}

export function LandingDifferences() {
  return (
    <section className="border-b border-white/10 bg-equine-navyDeep text-white" data-testid="landing-differences">
      <div className="max-w-7xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className="max-w-3xl mb-12">
          <div className={EYEBROW_DARK}>How it is different</div>
          <h2 className="es-hero text-4xl md:text-5xl text-white">
            Built for how barns <em className="es-hero-accent">really run</em>.
          </h2>
        </div>
        <div className="overflow-hidden rounded-2xl border border-white/10 bg-white/[0.04]">
          <div className="hidden md:grid grid-cols-2 border-b border-white/10 text-[11px] tracking-[0.2em] uppercase text-white/65">
            <div className="p-5">What usually happens</div>
            <div className="p-5 border-l border-white/10 text-equine-lavenderSoft">With <span className="normal-case">EquineSync</span></div>
          </div>
          {DIFFERENCES.map((row) => (
            <div key={row.id} className="grid grid-cols-1 md:grid-cols-2 border-b border-white/10 last:border-b-0" data-testid={`landing-difference-${row.id}`}>
              <div className="p-5 flex items-start gap-3 text-[14.5px] leading-relaxed text-white/65">
                <X className="w-4 h-4 mt-1 flex-shrink-0 text-white/50" aria-hidden="true" />
                <span><span className="md:hidden font-medium text-white/75">Usually: </span>{row.usual}</span>
              </div>
              <div className="p-5 pt-0 md:pt-5 md:border-l border-white/10 flex items-start gap-3 text-[14.5px] leading-relaxed text-white">
                <Check className="w-4 h-4 mt-1 flex-shrink-0 text-equine-lavenderSoft" aria-hidden="true" />
                <span><span className="md:hidden font-medium text-equine-lavenderSoft">With EquineSync: </span>{row.here}</span>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

export function LandingFounderNote() {
  return (
    <section className="border-b border-equine-hairline bg-equine-tertiary text-equine-ink" data-testid="landing-founder-note">
      <div className="max-w-4xl mx-auto px-6 md:px-12 py-20 md:py-24">
        <div className={EYEBROW_LIGHT}>{FOUNDER_TEASER.eyebrow}</div>
        <h2 className="es-hero text-4xl md:text-5xl text-equine-ink">{FOUNDER_TEASER.title}</h2>
        <p className="mt-6 text-base md:text-lg leading-relaxed text-equine-inkMuted">{FOUNDER_TEASER.body}</p>
        <Link
          to="/our-story"
          className="group mt-8 inline-flex items-center gap-2 rounded-full bg-equine-navy px-7 py-3.5 text-[14px] tracking-wide font-medium text-white hover:bg-equine-navyDeep transition-colors"
          data-testid="landing-our-story-link"
        >
          {FOUNDER_TEASER.link}
          <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
        </Link>
      </div>
    </section>
  );
}

export const HERO_CAPTURE = { clip: ownerUpdatesClip, still: ownerUpdatesStill, stillWebp: ownerUpdatesStillWebp };
