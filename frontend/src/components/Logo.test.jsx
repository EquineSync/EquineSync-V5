import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { Logo } from "./Logo";
import { SiteFooter } from "../pages/Landing";
import horseFrost from "../assets/brand/icon_horse_frost.png";
import horsePurple from "../assets/brand/icon_horse_purple.svg";
import horseFrostSquare from "../assets/brand/icon_horse_frost_square.png";
import horsePurpleSquare from "../assets/brand/icon_horse_purple_square.svg";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const show = (props = {}, ancestorTransform = "none") => render(
  <MemoryRouter initialEntries={["/billing"]}>
    <div data-testid="brand-parent" style={{ textTransform: ancestorTransform }}>
      <Logo {...props} />
    </div>
    <Location />
  </MemoryRouter>
);

function wordmark() {
  return screen.getByText("Equine", { selector: "span", exact: true }).parentElement;
}

test.each([
  ["default", {}, horsePurple, "#2A2A32", "#6E5A99"],
  ["light", { tone: "light" }, horsePurple, "#2A2A32", "#6E5A99"],
  ["dark", { tone: "dark" }, horseFrost, "#F7F8FA", "#B8AECF"],
  ["legacy navy", { onNavy: true }, horseFrost, "#F7F8FA", "#B8AECF"],
  ["explicit light over navy", { tone: "light", onNavy: true }, horsePurple, "#2A2A32", "#6E5A99"],
])("%s logo preserves exact adjacent brand text and approved color treatment", (_name, props, icon, equineColor, syncColor) => {
  show(props);
  // Raw textContent deliberately rejects whitespace and hyphens between the two colored spans.
  expect(wordmark().textContent).toBe("EquineSync");
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toHaveAttribute("src", icon);
  expect(screen.getByRole("link", { name: "EquineSync home", exact: true })).toHaveAttribute("href", "/");
  expect(screen.getByText("Equine", { selector: "span", exact: true })).toHaveStyle({ color: equineColor });
  expect(screen.getByText("Sync", { selector: "span", exact: true })).toHaveStyle({ color: syncColor });
  expect(screen.getByTestId("logo-tagline").textContent).toBe("Every Horse. Every Task. In Sync.");
});

test.each(["uppercase", "lowercase", "capitalize"])("wordmark and tagline retain their approved case under an inherited %s transform", (ancestorTransform) => {
  // JSDOM verifies this explicit CSS/DOM contract; release browser QA verifies actual pixels.
  const stylesheet = document.createElement("style");
  stylesheet.textContent = ".uppercase { text-transform: uppercase; } .lowercase { text-transform: lowercase; } .capitalize { text-transform: capitalize; }";
  document.head.appendChild(stylesheet);
  try {
    show({}, ancestorTransform);
    expect(getComputedStyle(screen.getByTestId("brand-parent")).textTransform).toBe(ancestorTransform);
    expect(wordmark().textContent).toBe("EquineSync");
    expect(getComputedStyle(wordmark()).textTransform).toBe("none");
    // A transform introduced on either colored span must not silently override the reset.
    for (const part of wordmark().querySelectorAll("*")) {
      expect(["", "none"]).toContain(getComputedStyle(part).textTransform);
    }
    expect(getComputedStyle(screen.getByTestId("logo-tagline")).textTransform).toBe("none");
  } finally {
    stylesheet.remove();
  }
});

test.each([
  ["light icon", { variant: "icon", tone: "light" }, horsePurpleSquare],
  ["dark icon", { variant: "icon", tone: "dark" }, horseFrostSquare],
  ["text hidden", { withText: false }, horsePurple],
])("%s retains the canonical accessible brand with and without a home link", (_name, props, icon) => {
  const view = show(props);
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toHaveAttribute("src", icon);
  expect(screen.getByRole("link", { name: "EquineSync home", exact: true }).textContent).toBe("");
  expect(screen.queryByTestId("logo-tagline")).not.toBeInTheDocument();
  view.unmount();

  show({ ...props, linkTo: null });
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toHaveAttribute("src", icon);
  expect(screen.getByTestId("logo").textContent).toBe("");
});

test.each(["light", "dark"])("unlinked %s wordmark keeps canonical text without adding a navigation target", (tone) => {
  show({ tone, linkTo: null, withTagline: false });
  expect(wordmark().textContent).toBe("EquineSync");
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.getByTestId("logo").textContent).toBe("EquineSync");
});

test("canonical home label keeps the configured destination", () => {
  show({ linkTo: "/dashboard" });
  fireEvent.click(screen.getByRole("link", { name: "EquineSync home", exact: true }));
  expect(screen.getByTestId("location").textContent).toBe("/dashboard");
});

test.each([
  ["light", { tone: "light" }, "#667085", "#6E5A99"],
  ["dark", { tone: "dark" }, "#BCC9D6", "#B8AECF"],
])("stacked %s tagline is three stepped italic lines ending in a Sync-coloured In Sync.", (_name, props, taglineColor, syncColor) => {
  show({ ...props, variant: "stacked", taglineSize: 10 });
  const tagline = screen.getByTestId("logo-tagline");
  expect(tagline.textContent).toBe("Every Horse. Every Task. In Sync.");
  expect(tagline).toHaveClass("es-tagline", "es-tagline--stepped");
  expect(tagline).toHaveStyle({ color: taglineColor, fontStyle: "italic", textTransform: "none" });
  const lines = [...tagline.querySelectorAll(".es-tagline-line")];
  expect(lines.map((line) => line.textContent)).toEqual(["Every Horse.", "Every Task.", "In Sync."]);
  expect(lines[0]).not.toHaveAttribute("style");
  expect(lines[1]).not.toHaveAttribute("style");
  expect(lines[2]).toHaveClass("es-tagline-line--sync");
  expect(lines[2]).toHaveStyle({ color: syncColor });
  // The 14px floor still applies to the requested size; CSS scales it by 1.2 for the italic.
  expect(screen.getByTestId("logo-home-link").style.getPropertyValue("--es-tagline-size")).toBe("0.875rem");
});

test("horizontal tagline keeps its one-colour upright treatment", () => {
  show({ tone: "dark" });
  const tagline = screen.getByTestId("logo-tagline");
  expect(tagline).not.toHaveClass("es-tagline--stepped");
  expect(tagline).toHaveStyle({ color: "#BCC9D6", fontStyle: "normal" });
  for (const line of tagline.querySelectorAll(".es-tagline-line")) {
    expect(line).not.toHaveAttribute("style");
  }
});

test("the site footer's In Sync. is large text, so its Sync colour clears 3:1 on lavender", () => {
  render(<MemoryRouter><SiteFooter /></MemoryRouter>);
  const size = parseFloat(screen.getByTestId("logo").style.getPropertyValue("--es-tagline-size")) * 16;
  expect(size).toBe(16);
  // index.css draws the stacked tagline at 1.2x; bold text is "large" from 14pt (18.67px).
  expect(size * 1.2).toBeGreaterThanOrEqual((14 * 4) / 3);
  expect(screen.getByText("In Sync.")).toHaveStyle({ color: "#6E5A99" });
});

test.each([["purple", "#6E5A99"], ["blue_grey", "#3A6788"], ["lagoon", "#3A6B6C"]])(
  "the %s horse, wide and square, draws its sync lines at full strength, so they show on a light ground", (name, sync) => {
    const fs = require("fs");
    const path = require("path");
    for (const frame of ["", "_square"]) {
      const svg = fs.readFileSync(path.resolve(__dirname, `../assets/brand/icon_horse_${name}${frame}.svg`), "utf8");
      expect(svg.match(/fill="[^"]+"/g)).toEqual([`fill="${sync}"`, 'fill="#232734"']);
      expect(svg).not.toMatch(/opacity/);
    }
  });
