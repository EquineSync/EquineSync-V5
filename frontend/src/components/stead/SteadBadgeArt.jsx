// EquineSync Stead, V5 badge art (fresh superseding version, FD-2026-09-20-29).
// Pure SVG, no text, no interaction. Palette: the approved lavender accents.
import React from "react";

export default function SteadBadgeArt() {
  return (
    <svg viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" focusable="false" aria-hidden="true">
      <circle cx="32" cy="32" r="30" fill="#F7F5FA" stroke="#B8AECF" strokeWidth="2" />
      <circle cx="32" cy="32" r="24.5" fill="none" stroke="#D8D2E3" strokeWidth="1" />
      {/* horseshoe, open at the top */}
      <path
        d="M20 22 C18 30, 19 40, 25 46 C29 50, 35 50, 39 46 C45 40, 46 30, 44 22"
        fill="none" stroke="#A593C0" strokeWidth="4.5" strokeLinecap="round"
      />
      <circle cx="20.5" cy="21" r="2.6" fill="#A593C0" />
      <circle cx="43.5" cy="21" r="2.6" fill="#A593C0" />
      {/* four-point star */}
      <path d="M32 20 L33.8 28.2 L42 30 L33.8 31.8 L32 40 L30.2 31.8 L22 30 L30.2 28.2 Z" fill="#2A2A32" opacity="0.85" />
    </svg>
  );
}
