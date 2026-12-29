import React from "react";
import { Link } from "react-router-dom";
import horseFrost from "../assets/brand/icon_horse_frost.png";
import horsePurple from "../assets/brand/icon_horse_purple.svg";
import horseBlueGrey from "../assets/brand/icon_horse_blue_grey.svg";
import horseLagoon from "../assets/brand/icon_horse_lagoon.svg";
import horseFrostSquare from "../assets/brand/icon_horse_frost_square.png";
import horsePurpleSquare from "../assets/brand/icon_horse_purple_square.svg";
import horseBlueGreySquare from "../assets/brand/icon_horse_blue_grey_square.svg";
import horseLagoonSquare from "../assets/brand/icon_horse_lagoon_square.svg";

// The approved logo versions for the app's looks (docs/brand/kit/logo-variations: deep-ice and deep-lagoon), framed like
// the horse files above so the mark keeps its size.
const CIRCUITS = {
  "blue-grey": { horse: horseBlueGrey, square: horseBlueGreySquare, sync: "#3A6788" },
  lagoon: { horse: horseLagoon, square: horseLagoonSquare, sync: "#3A6B6C" },
};

/**
 * Official EquineSync brand mark (Phase 8B).
 * Running-horse icon (frost-on-transparent for dark surfaces, graphite with sync lines in the
 * "Sync" purple for light, as in public/brand/mark-on-light.svg)
 * paired with a CSS-composed "EquineSync" wordmark — "Sync" in Smoky Lilac.
 *
 * API preserved from the previous placeholder: `size`, `withText`, `onNavy`.
 * Added (additive, optional): `variant` ('horizontal' | 'stacked' | 'icon'), `tone` ('dark' | 'light').
 *
 * `align` applies to 'stacked' only and centres the lockup for the landing
 * footer and the signup wizard; it defaults to 'start' so the landing header
 * is unchanged.
 *
 * 'stacked' is the Primary Logo of the brand guide's Logo Usage System: the
 * horse mark with the wordmark beneath it and the tagline beneath that, for
 * the website hero. Its tagline is three stepped lines in Libre Bodoni Italic
 * ending in a bolder "In Sync." in the wordmark's "Sync" colour (founder,
 * 13 Dec 2026), matching the stacked lockup files in public/brand.
 * 'horizontal' remains the Secondary Compact Lockup used by
 * dashboard nav, mobile headers and footers, and is unchanged.
 */
export const Logo = ({
  size = 36,
  withText = true,
  onNavy = false,
  variant = "horizontal",
  align = "start",
  tone,
  linkTo = "/",
  wordmarkSize,
  taglineSize,
  withTagline = true,
  circuits,   // a look's id (lib/looks.js): its circuit lines and "Sync", on light grounds in the horizontal lockup and the icon
}) => {
  const dark = tone ? tone === "dark" : onNavy;
  // Numeric legacy sizes are CSS-pixel equivalents at a 16px root. Enforce
  // readable floors in rem so text resizing also enlarges the brand treatment.
  const constrained = Number.isFinite(wordmarkSize) && wordmarkSize < 24;
  const typeStyle = {
    ...(Number.isFinite(wordmarkSize) && { "--es-wordmark-size": `${Math.max(24, wordmarkSize) / 16}rem` }),
    ...(Number.isFinite(taglineSize) && { "--es-tagline-size": `${Math.max(14, taglineSize) / 16}rem` }),
  };

  // Guide 22 logo color application (logo-color correctness only; not an app-palette change)
  const equineColor = dark ? "#F7F8FA" : "#2A2A32";
  const version = dark || variant === "stacked" ? undefined : CIRCUITS[circuits];
  const syncColor = dark ? "#B8AECF" : version?.sync || "#6E5A99";
  // The signed-in menu is tinted, so the tagline there is a step darker to stay at 4.5:1 in every look.
  const taglineColor = dark ? "#BCC9D6" : circuits ? "#566074" : "#667085";

  const iconSrc = variant === "icon"
    ? (dark ? horseFrostSquare : version?.square || horsePurpleSquare)
    : (dark ? horseFrost : version?.horse || horsePurple);

  const stacked = variant === "stacked";

  const iconEl = (
    <img
      src={iconSrc}
      alt="EquineSync"
      style={{ height: size, width: "auto" }}
      className="object-contain shrink-0 select-none transition-opacity duration-300 group-hover/logo:opacity-80"
      draggable={false}
    />
  );

  const Wrapper = linkTo ? Link : "span";
  const wrapperProps = linkTo
    ? { to: linkTo, "aria-label": "EquineSync home" }
    : {};

  if (variant === "icon" || !withText) {
    return (
      <Wrapper
        {...wrapperProps}
        className="group/logo inline-flex items-center focus:outline-none focus-visible:ring-2 focus-visible:ring-equine-lavenderSoft/70 focus-visible:ring-offset-2 focus-visible:ring-offset-transparent"
        data-testid={linkTo ? "logo-home-link" : "logo"}
      >
        {iconEl}
      </Wrapper>
    );
  }

  return (
    <Wrapper
      {...wrapperProps}
      className={`es-logo ${constrained ? "es-logo--constrained" : ""} group/logo flex ${stacked ? `flex-col gap-2 ${align === "center" ? "items-center text-center" : "items-start"}` : "items-center gap-3"} focus:outline-none focus-visible:ring-2 focus-visible:ring-equine-lavenderSoft/70 focus-visible:ring-offset-2 focus-visible:ring-offset-transparent`}
      style={typeStyle}
      data-testid={linkTo ? "logo-home-link" : "logo"}
    >
      {iconEl}
      <div className="es-logo-copy">
        <div className="es-wordmark" style={{ textTransform: "none", fontStyle: "normal" }}>
          <span style={{ color: equineColor }}>Equine</span>
          <span style={{ color: syncColor }}>Sync</span>
        </div>
        {withTagline && (
          <div
            className={stacked ? "es-tagline es-tagline--stepped" : "es-tagline"}
            data-testid="logo-tagline"
            style={{ color: taglineColor, textTransform: "none", fontStyle: stacked ? "italic" : "normal" }}
          >
            {/* Stacked: three stepped lines (index.css). The spaces keep the text
                "Every Horse. Every Task. In Sync." for copy and assistive technology. */}
            <span className="es-tagline-line whitespace-nowrap">Every Horse.</span>{" "}
            <span className="es-tagline-line whitespace-nowrap">Every Task.</span>{" "}
            <span
              className="es-tagline-line es-tagline-line--sync whitespace-nowrap"
              style={stacked ? { color: syncColor } : undefined}
            >
              In Sync.
            </span>
          </div>
        )}
      </div>
    </Wrapper>
  );
};
