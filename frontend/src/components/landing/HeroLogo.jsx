// The logo as the home page's opening moment: the horse draws in, the name and
// tagline rise under it, then light runs along the sync lines to their
// connector rings in a loop. The web form of the approved "circuit pulse"
// animation (docs/brand/marketing/animation), in its lilac light: a white core
// with a Deep Lilac glow.
//
// All CSS on the logo's own shapes (index.css, "Hero logo"), so it stays sharp
// at any size. Reduced motion shows the finished logo, still. The pulse
// repeats without end, so a Pause button stops it (WCAG 2.2.2).
import React, { useId, useState } from "react";
import { Pause, Play } from "lucide-react";
import { MARK_CIRCUITS, MARK_OUTLINE, MARK_VIEWBOX, SYNC_RINGS, SYNC_TRACKS } from "./heroLogoPaths";

// Written out whole: Tailwind drops any class it cannot find in the source.
const LIGHT = ["es-pulse-tail-3", "es-pulse-tail-2", "es-pulse-tail-1", "es-pulse-core"];

const timing = ({ delay }) => ({ "--es-pulse-delay": `${delay}s` });

export default function HeroLogo() {
  const [paused, setPaused] = useState(false);
  const clip = `es-sync-${useId().replace(/:/g, "")}`;
  return (
    <div className={`es-hero-logo ${paused ? "is-paused" : ""}`} data-testid="hero-logo">
      <div role="img" aria-label="EquineSync. Every Horse. Every Task. In Sync.">
        <div className="es-hero-mark" aria-hidden="true">
          <svg viewBox={MARK_VIEWBOX} className="es-hero-mark-outline">
            <path d={MARK_OUTLINE} fill="#232734" fillRule="evenodd" />
          </svg>
          <svg viewBox={MARK_VIEWBOX} className="es-hero-mark-circuits">
            <defs>
              <clipPath id={clip}>
                <path d={MARK_CIRCUITS} clipRule="evenodd" />
              </clipPath>
            </defs>
            <path d={MARK_CIRCUITS} fill="#6E5A99" fillRule="evenodd" />
            <g className="es-pulse-glow">
              {SYNC_TRACKS.map((track) => (
                <path key={track.d} d={track.d} pathLength="100" className="es-pulse es-pulse-halo" style={timing(track)} />
              ))}
            </g>
            <g clipPath={`url(#${clip})`}>
              {SYNC_TRACKS.map((track) => (
                <React.Fragment key={track.d}>
                  {/* Four strokes sharing one head: their overlap fades the tail. */}
                  {LIGHT.map((part) => (
                    <path key={part} d={track.d} pathLength="100" className={`es-pulse ${part}`} style={timing(track)} />
                  ))}
                </React.Fragment>
              ))}
              {SYNC_RINGS.map((ring) => (
                <circle key={`${ring.cx}-${ring.cy}`} cx={ring.cx} cy={ring.cy} r="15" className="es-pulse-ring" />
              ))}
            </g>
          </svg>
        </div>
        <div className="es-hero-name" aria-hidden="true">
          <span className="text-equine-ink">Equine</span>
          <span className="text-[#6E5A99]">Sync</span>
        </div>
        <div className="es-hero-tagline" aria-hidden="true">
          <span>Every Horse.</span> <span>Every Task.</span> <span>In Sync.</span>
        </div>
      </div>
      <button
        type="button"
        onClick={() => setPaused((value) => !value)}
        aria-label={paused ? "Play the logo animation" : "Pause the logo animation"}
        className="es-hero-logo-toggle tap-44"
        data-testid="hero-logo-toggle"
      >
        {paused ? <Play className="h-4 w-4" aria-hidden="true" /> : <Pause className="h-4 w-4" aria-hidden="true" />}
      </button>
    </div>
  );
}
