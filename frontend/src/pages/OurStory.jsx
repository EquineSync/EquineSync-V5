// The founder's story, approved by the founder on 14 Dec 2026. Its words
// live in lib/landingContent.js (FOUNDER_STORY); this file is layout only.
// The photographs are the founder's own, of Zoe and Valencia, published with
// the founder's permission.
import React from "react";
import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { FOUNDER_STORY } from "../lib/landingContent";
import { MarketingShell, PageIntro } from "./Landing";
import ribbonsJpg from "../assets/story/zoe-valencia-ribbons.jpg";
import ribbonsWebp from "../assets/story/zoe-valencia-ribbons.webp";
import winterJpg from "../assets/story/zoe-valencia-winter.jpg";
import winterWebp from "../assets/story/zoe-valencia-winter.webp";
import fenceJpg from "../assets/story/zoe-pasture-fence.jpg";
import fenceWebp from "../assets/story/zoe-pasture-fence.webp";

const Photo = ({ jpg, webp, alt, className }) => (
  <picture className="contents">
    <source srcSet={webp} type="image/webp" />
    <img src={jpg} alt={alt} loading="lazy" decoding="async" className={`w-full h-full object-cover rounded-2xl ${className}`} />
  </picture>
);

export default function OurStory() {
  return (
    <MarketingShell title="Our story" testId="our-story-page">
      <PageIntro eyebrow={FOUNDER_STORY.eyebrow} title={FOUNDER_STORY.headline}>
        {FOUNDER_STORY.intro}
      </PageIntro>
      <section className="bg-equine-frost text-equine-charcoal">
        <div className="max-w-7xl mx-auto px-6 md:px-12 pb-20 md:pb-24 grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-16 items-start">
          <figure className="lg:col-span-5 m-0 lg:sticky lg:top-8">
            <div className="grid grid-cols-2 gap-3">
              <div className="col-span-2 aspect-[4/3]">
                <Photo jpg={ribbonsJpg} webp={ribbonsWebp} alt="Zoe beside Valencia, who wears two blue first-place ribbons" />
              </div>
              <div className="aspect-square">
                <Photo jpg={winterJpg} webp={winterWebp} alt="Zoe with Valencia in winter, Valencia's bridle hung with show ribbons" />
              </div>
              <div className="aspect-square">
                <Photo jpg={fenceJpg} webp={fenceWebp} alt="Zoe at a pasture fence with Rita, who is wearing a fly sheet" />
              </div>
            </div>
            <figcaption className="mt-3 text-sm">Zoe with Valencia, and at the pasture fence.</figcaption>
          </figure>
          <article className="lg:col-span-7" data-testid="founder-story">
            <h2 className="es-hero text-4xl md:text-5xl">{FOUNDER_STORY.title}</h2>
            {FOUNDER_STORY.paragraphs.map((paragraph) => (
              <p key={paragraph} className="mt-6 text-[18px] leading-[1.75] max-w-[62ch]">{paragraph}</p>
            ))}
            <p className="mt-8 font-display italic text-2xl" data-testid="story-sign-off">{FOUNDER_STORY.signOff}</p>
            <div className="mt-10 flex flex-wrap gap-4">
              <Link
                to="/join"
                className="group inline-flex items-center gap-2 rounded-full bg-equine-lilac px-7 py-3.5 text-[16px] font-semibold text-equine-charcoal hover:bg-equine-lavender transition-colors"
                data-testid="story-join-cta"
              >
                Join EquineSync <ArrowRight className="w-4 h-4" aria-hidden="true" />
              </Link>
              <Link
                to="/how-it-works"
                className="inline-flex items-center rounded-full border-[1.5px] border-equine-charcoal px-6 py-3.5 text-[16px] font-semibold text-equine-charcoal hover:bg-equine-lilacMist transition-colors"
                data-testid="story-how-it-works"
              >
                See how it works
              </Link>
            </div>
          </article>
        </div>
      </section>
    </MarketingShell>
  );
}
