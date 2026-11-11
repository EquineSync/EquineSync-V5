// Frames for real product captures on the public pages: a phone, or a browser
// window. Pure CSS, so there is no device artwork to license or keep current.
//
// A capture is a still, or a short silent loop (an animated WebP built from
// real screenshots of the app). A loop always comes with its still: that is
// what a reader who asks for reduced motion sees, since an animated image
// cannot be paused the way a video can.
import React, { useEffect, useState } from "react";

const usePrefersReducedMotion = () => {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return undefined;
    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(query.matches);
    sync();
    query.addEventListener?.("change", sync);
    return () => query.removeEventListener?.("change", sync);
  }, []);
  return reduced;
};

function Capture({ still, stillWebp, clip, alt, eager, className }) {
  const reduced = usePrefersReducedMotion();
  const loading = eager ? "eager" : "lazy";
  if (clip && !reduced) {
    return <img src={clip} alt={alt} loading={loading} decoding="async" className={className} data-capture="loop" />;
  }
  return (
    <picture className="contents">
      {stillWebp && <source srcSet={stillWebp} type="image/webp" />}
      <img src={still} alt={alt} loading={loading} decoding="async" className={className} data-capture="still" />
    </picture>
  );
}

export function PhoneFrame({ still, stillWebp, clip, alt, eager = false, className = "" }) {
  return (
    <div
      className={`relative mx-auto w-full max-w-[290px] rounded-[2.4rem] border border-white/15 bg-equine-navyDeep p-2.5 shadow-[0_40px_90px_-40px_rgba(0,0,0,0.85)] ${className}`}
      data-testid="landing-phone-frame"
    >
      <div className="overflow-hidden rounded-[1.9rem] bg-white aspect-[390/844]">
        <Capture still={still} stillWebp={stillWebp} clip={clip} alt={alt} eager={eager} className="block h-full w-full object-cover object-top" />
      </div>
    </div>
  );
}

export function BrowserFrame({ still, stillWebp, clip, alt, aspect = "944 / 590", eager = false, className = "" }) {
  return (
    <div
      className={`overflow-hidden rounded-xl border border-white/15 bg-equine-navyDeep shadow-[0_40px_90px_-45px_rgba(0,0,0,0.85)] ${className}`}
      data-testid="landing-browser-frame"
    >
      <div className="flex items-center gap-1.5 px-3.5 py-2.5 border-b border-white/10" aria-hidden="true">
        <span className="h-2 w-2 rounded-full bg-white/25" />
        <span className="h-2 w-2 rounded-full bg-white/25" />
        <span className="h-2 w-2 rounded-full bg-white/25" />
      </div>
      <div className="bg-white" style={{ aspectRatio: aspect }}>
        <Capture still={still} stillWebp={stillWebp} clip={clip} alt={alt} eager={eager} className="block h-full w-full object-cover object-top" />
      </div>
    </div>
  );
}
