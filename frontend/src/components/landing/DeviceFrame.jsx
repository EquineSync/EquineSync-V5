// Frames for real product captures on the public pages: a phone, or a browser
// window. Pure CSS, so there is no device artwork to license or keep current.
//
// A capture is a still, or a short silent loop (an animated WebP built from
// real screenshots of the app). A loop always comes with its still, because
// an animated image cannot be paused the way a video can: the still is what a
// reader who asks for reduced motion sees, and what the Pause button shows.
// The loops repeat without end, so the button is what lets any reader stop
// one (WCAG 2.2.2).
import React, { useEffect, useState } from "react";

const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";
const readsReducedMotion = () => typeof window !== "undefined" && !!window.matchMedia && window.matchMedia(REDUCED_MOTION).matches;

// Read on the first render, not in an effect: the app renders in the browser
// only, and waiting for an effect would request the loop before swapping it.
const usePrefersReducedMotion = () => {
  const [reduced, setReduced] = useState(readsReducedMotion);
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return undefined;
    const query = window.matchMedia(REDUCED_MOTION);
    const sync = () => setReduced(query.matches);
    sync();
    query.addEventListener?.("change", sync);
    return () => query.removeEventListener?.("change", sync);
  }, []);
  return reduced;
};

// `label` is a few words naming what the capture shows. A page can carry
// several loops, and the Pause buttons need names that tell them apart.
function Capture({ still, stillWebp, clip, alt, label, eager, className }) {
  const reduced = usePrefersReducedMotion();
  const [paused, setPaused] = useState(false);
  const loading = eager ? "eager" : "lazy";
  const moving = Boolean(clip) && !reduced;
  const verb = paused ? "Play" : "Pause";
  return (
    <>
      {moving && !paused ? (
        <img src={clip} alt={alt} loading={loading} decoding="async" className={className} data-capture="loop" />
      ) : (
        <picture className="contents">
          {stillWebp && <source srcSet={stillWebp} type="image/webp" />}
          <img src={still} alt={alt} loading={loading} decoding="async" className={className} data-capture="still" />
        </picture>
      )}
      {moving && (
        <button
          type="button"
          onClick={() => setPaused((value) => !value)}
          aria-label={label ? `${verb} animation: ${label}` : `${verb} this animation`}
          className="tap-44 absolute bottom-2 right-2 rounded-full border border-white/20 bg-equine-navyDeep px-4 text-[13px] font-medium tracking-wide text-white hover:bg-equine-navy focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-navyDeep"
          data-testid="landing-capture-toggle"
        >
          {paused ? "Play" : "Pause"}
        </button>
      )}
    </>
  );
}

export function PhoneFrame({ still, stillWebp, clip, alt, label, eager = false, className = "" }) {
  return (
    <div
      className={`relative mx-auto w-full max-w-[290px] rounded-[2.4rem] border border-white/15 bg-equine-navyDeep p-2.5 shadow-[0_30px_70px_-30px_rgba(60,50,90,0.45)] ${className}`}
      data-testid="landing-phone-frame"
    >
      <div className="relative overflow-hidden rounded-[1.9rem] bg-white aspect-[390/844]">
        <Capture still={still} stillWebp={stillWebp} clip={clip} alt={alt} label={label} eager={eager} className="block h-full w-full object-cover object-top" />
      </div>
    </div>
  );
}

export function BrowserFrame({ still, stillWebp, clip, alt, label, aspect = "944 / 590", eager = false, className = "" }) {
  return (
    <div
      className={`overflow-hidden rounded-xl border border-white/15 bg-equine-navyDeep shadow-[0_30px_70px_-35px_rgba(60,50,90,0.45)] ${className}`}
      data-testid="landing-browser-frame"
    >
      <div className="flex items-center gap-1.5 px-3.5 py-2.5 border-b border-white/10" aria-hidden="true">
        <span className="h-2 w-2 rounded-full bg-white/25" />
        <span className="h-2 w-2 rounded-full bg-white/25" />
        <span className="h-2 w-2 rounded-full bg-white/25" />
      </div>
      <div className="relative bg-white" style={{ aspectRatio: aspect }}>
        <Capture still={still} stillWebp={stillWebp} clip={clip} alt={alt} label={label} eager={eager} className="block h-full w-full object-cover object-top" />
      </div>
    </div>
  );
}
