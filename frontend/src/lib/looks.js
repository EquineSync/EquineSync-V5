import { createContext, useContext } from "react";

// The signed-in app's colours, chosen by each person (founder, 17 Dec 2026). The server keeps the choice on the account
// (routes/account.py AccountLookBody) and /auth/me returns it as app_look; index.css holds each look's colours.
// The swatch class is written out in full: Tailwind drops a component class whose whole name is in no source file.
export const LOOKS = [
  { id: "lilac", name: "Lilac", about: "Soft purple, like our website", swatch: "look-swatch-lilac" },
  { id: "blue-grey", name: "Blue-gray", about: "Calm and neutral", swatch: "look-swatch-blue-grey" },
  { id: "lagoon", name: "Lagoon", about: "Clear teal", swatch: "look-swatch-lagoon" },
];
// Lilac to start, as on the website; a person chooses at first sign-in (components/LookFirstChoice.jsx) or in Settings.
export const DEFAULT_LOOK = "lilac";

// A value this version does not know (from a newer one, or damaged) reads as the starting look.
export const lookFor = (user) => (LOOKS.some((look) => look.id === user?.app_look) ? user.app_look : DEFAULT_LOOK);

// The look on screen now: the shell's, which can be one the person is trying, else the account's.
export const LookContext = createContext(null);
export const useLook = (user) => useContext(LookContext) || lookFor(user);

// On <html>, not the shell's own element: dialogs and menus are drawn outside the shell.
export const applyLook = (id) => { document.documentElement.dataset.look = id; };
export const clearLook = () => { delete document.documentElement.dataset.look; };
