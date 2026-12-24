import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ScreensAtNight, { SCREENS_AT_NIGHT_PATH } from "./ScreensAtNight";

const show = () => render(<MemoryRouter><ScreensAtNight /></MemoryRouter>);

test("it lives under Settings", () => {
  expect(SCREENS_AT_NIGHT_PATH).toBe("/settings/screens-at-night");
});

test("it says the app stays light and the phone's own settings dim it", () => {
  show();
  expect(screen.getByRole("heading", { level: 1, name: "Screens at Night" })).toBeInTheDocument();
  expect(screen.getByTestId("night-today")).toHaveTextContent("EquineSync's pages stay light, even when your phone is set to dark mode.");
});

test("it names the phone settings for Apple and Android, with where to find each", () => {
  show();
  const apple = within(screen.getByTestId("night-apple"));
  for (const name of ["Night Shift", "Reduce White Point", "A quick switch", "Brightness"]) expect(apple.getByText(name)).toBeInTheDocument();
  expect(apple.getByText("Settings, then Accessibility, then Display & Text Size, then Reduce White Point.")).toBeInTheDocument();
  // iPhones and iPads differ: the button to press three times, and where Control Center opens.
  expect(apple.getByText(/the side button on an iPhone, the top button on an iPad, or the Home button if yours has one/)).toBeInTheDocument();
  expect(apple.getByText(/On an iPhone with a Home button, swipe up from the bottom instead\./)).toBeInTheDocument();
  const android = within(screen.getByTestId("night-android"));
  for (const name of ["Night Light or Eye comfort shield", "Extra dim", "A quick switch"]) expect(android.getByText(name)).toBeInTheDocument();
  expect(screen.getByTestId("night-search")).toHaveTextContent("type the setting's name");
});

test("it promises no night look and leads back to Settings", () => {
  show();
  expect(document.body.textContent).not.toMatch(/night look|dark theme|coming soon/i);
  expect(screen.getByRole("link", { name: "Back to Settings" })).toHaveAttribute("href", "/settings");
});
