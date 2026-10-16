import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { Logo } from "./Logo";
import horseFrost from "../assets/brand/icon_horse_frost.png";
import horseDark from "../assets/brand/icon_horse_dark.png";
import horseFrostSquare from "../assets/brand/icon_horse_frost_square.png";
import horseDarkSquare from "../assets/brand/icon_horse_dark_square.png";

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
  ["default", {}, horseDark, "#2A2A32", "#6E5A99"],
  ["light", { tone: "light" }, horseDark, "#2A2A32", "#6E5A99"],
  ["dark", { tone: "dark" }, horseFrost, "#F7F8FA", "#B8AECF"],
  ["legacy navy", { onNavy: true }, horseFrost, "#F7F8FA", "#B8AECF"],
  ["explicit light over navy", { tone: "light", onNavy: true }, horseDark, "#2A2A32", "#6E5A99"],
])("%s logo preserves exact adjacent brand text and approved color treatment", (_name, props, icon, equineColor, syncColor) => {
  show(props);
  // Raw textContent deliberately rejects whitespace and hyphens between the two colored spans.
  expect(wordmark().textContent).toBe("EquineSync");
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toHaveAttribute("src", icon);
  expect(screen.getByRole("link", { name: "EquineSync home", exact: true })).toHaveAttribute("href", "/");
  expect(screen.getByText("Equine", { selector: "span", exact: true })).toHaveStyle({ color: equineColor });
  expect(screen.getByText("Sync", { selector: "span", exact: true })).toHaveStyle({ color: syncColor });
  expect(screen.getByText("Every Horse. Every Task. In Sync.", { exact: true })).toHaveClass("uppercase");
});

test.each(["uppercase", "lowercase", "capitalize"])("wordmark resets an inherited %s transform without changing the tagline", (ancestorTransform) => {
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
    expect(getComputedStyle(screen.getByText("Every Horse. Every Task. In Sync.")).textTransform).toBe("uppercase");
  } finally {
    stylesheet.remove();
  }
});

test.each([
  ["light icon", { variant: "icon", tone: "light" }, horseDarkSquare],
  ["dark icon", { variant: "icon", tone: "dark" }, horseFrostSquare],
  ["text hidden", { withText: false }, horseDark],
])("%s retains the canonical accessible brand with and without a home link", (_name, props, icon) => {
  const view = show(props);
  expect(screen.getByRole("img", { name: "EquineSync", exact: true })).toHaveAttribute("src", icon);
  expect(screen.getByRole("link", { name: "EquineSync home", exact: true }).textContent).toBe("");
  expect(screen.queryByText("Every Horse. Every Task. In Sync.")).not.toBeInTheDocument();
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
