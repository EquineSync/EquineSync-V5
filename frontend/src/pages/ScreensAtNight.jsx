// Screens at night (founder, 20 Dec 2026): how to dim and warm a phone or tablet for night checks, with the phone's own
// settings. EquineSync has no night look yet (NAV-REQ-014 holds a dark choice back until every screen has been
// checked in it; docs/brand/night-look-plan.md is the plan), and the app does not follow the phone's dark mode: nothing
// in src reads prefers-color-scheme. So this page only names the phone's settings. Menus move between phone and system
// versions, so each step also says what to search for in the phone's Settings.
import React from "react";
import { Link } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";

export const SCREENS_AT_NIGHT_PATH = "/settings/screens-at-night";

const Step = ({ name, does, where }) => (
  <li className="py-3 border-t border-equine-hairline first:border-t-0">
    <p className="font-medium text-equine-ink">{name}</p>
    <p className="text-[15px] text-equine-ink mt-1">{does}</p>
    <p className="text-sm text-equine-inkMuted mt-1">{where}</p>
  </li>
);

export default function ScreensAtNight() {
  return (
    <div className="max-w-3xl">
      <PageHeader eyebrow="Settings · Colors" title="Screens at Night"
        subtitle="Dim your phone or tablet for night checks in the barn." />

      <Card data-testid="night-today">
        <h2 className="font-display text-2xl">What Works Today</h2>
        <p className="text-[15px] text-equine-ink mt-2">
          EquineSync's pages stay light, even when your phone is set to dark mode. Your phone can still dim and warm
          the whole screen, EquineSync included. These are your phone's own settings, so they change every app, and
          you turn them off the same way.
        </p>
      </Card>

      <Card className="mt-6" data-testid="night-apple">
        <h2 className="font-display text-2xl">iPhone and iPad</h2>
        <ul className="mt-2">
          <Step name="Night Shift" does="Warms the screen's colors. You can set it to come on at sunset."
            where="Settings, then Display & Brightness, then Night Shift." />
          <Step name="Reduce White Point" does="Tones down bright whites, so a white page glares less in a dark aisle."
            where="Settings, then Accessibility, then Display & Text Size, then Reduce White Point." />
          <Step name="A quick switch" does="Turn Reduce White Point on and off with three quick presses: the side button on an iPhone, the top button on an iPad, or the Home button if yours has one."
            where="Settings, then Accessibility, then Accessibility Shortcut, and choose Reduce White Point." />
          <Step name="Brightness" does="Lower it before you walk into the barn."
            where="Swipe down from the top-right corner and drag the brightness slider. On an iPhone with a Home button, swipe up from the bottom instead." />
        </ul>
      </Card>

      <Card className="mt-6" data-testid="night-android">
        <h2 className="font-display text-2xl">Android Phones and Tablets</h2>
        <p className="text-sm text-equine-inkMuted mt-2">The names and menus differ between phone makers.</p>
        <ul className="mt-2">
          <Step name="Night Light or Eye comfort shield"
            does="Warms the screen's colors. Pixel phones call it Night Light, Samsung phones Eye comfort shield."
            where="Settings, then Display. You can also turn it on from Quick Settings." />
          <Step name="Extra dim" does="Dims the screen below its lowest brightness."
            where="Settings, then Accessibility, then Extra dim. On newer phones it is part of the brightness slider." />
          <Step name="A quick switch" does="Add either one to Quick Settings so it is one tap away."
            where="Swipe down twice from the top of the screen, tap Edit, and drag the tile in." />
        </ul>
      </Card>

      <Card className="mt-6" data-testid="night-search">
        <h2 className="font-display text-2xl">Can't Find a Setting?</h2>
        <p className="text-[15px] text-equine-ink mt-2">
          Open your phone's Settings and type the setting's name, such as Night Shift or Extra dim, in the search bar
          at the top.
        </p>
        <p className="text-[15px] mt-4">
          <Link to="/settings" className="underline">Back to Settings</Link>
        </p>
      </Card>
    </div>
  );
}
