import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import HeroLogo from "../components/landing/HeroLogo";
import { StoryTeaser } from "./Landing";
import OurStory from "./OurStory";
import { HowItWorksPage, JoinPage, PricingPage } from "./SitePages";
import { FOUNDER_STORY } from "../lib/landingContent";
import { api } from "../lib/api";

jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const page = (node, at = "/") => render(<MemoryRouter initialEntries={[at]}>{node}</MemoryRouter>);

beforeEach(() => {
  // The plan catalogue and the demo form never answer, so each page stays in
  // its loading state (this project resets mocks before every test).
  api.get.mockImplementation(() => new Promise(() => {}));
  window.scrollTo = jest.fn();
  window.matchMedia = jest.fn().mockImplementation((query) => ({
    matches: false, media: query, addEventListener: jest.fn(), removeEventListener: jest.fn(),
  }));
});

test("the header's page links open pages, not sections of the home page", () => {
  page(<JoinPage />, "/join");
  const header = screen.getByTestId("site-header");
  expect(within(header).getByTestId("nav-how-it-works")).toHaveAttribute("href", "/how-it-works");
  expect(within(header).getByTestId("nav-our-story")).toHaveAttribute("href", "/our-story");
  expect(within(header).getByTestId("nav-pricing")).toHaveAttribute("href", "/pricing");
  expect(within(header).getByTestId("nav-join-cta")).toHaveAttribute("href", "/join");
  header.querySelectorAll("a").forEach((link) => expect(link.getAttribute("href")).not.toMatch(/#/));
});

test("each page opens at its top and names itself in the browser tab", () => {
  page(<HowItWorksPage />, "/how-it-works");
  expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
  expect(document.title).toBe("How it works | EquineSync");
});

test("the story page carries the approved story, every paragraph, with its photographs described", () => {
  page(<OurStory />, "/our-story");
  const story = screen.getByTestId("founder-story");
  expect(within(story).getByRole("heading", { level: 2 })).toHaveTextContent(FOUNDER_STORY.title);
  FOUNDER_STORY.paragraphs.forEach((paragraph) => expect(story).toHaveTextContent(paragraph));
  const photos = screen.getAllByRole("img").filter((img) => img.getAttribute("alt"));
  expect(photos).toHaveLength(3);
  photos.forEach((img) => expect(img.getAttribute("alt").length).toBeGreaterThan(20));
});

test("the pricing page asks the live catalogue for prices and shows none of its own while it loads", () => {
  page(<PricingPage />, "/pricing");
  expect(screen.getByTestId("pricing-loading")).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Pricing that respects your time.");
});

test("the join page offers every role and a way to every other kind of sign-up", () => {
  page(<JoinPage />, "/join");
  ["horse_owner", "barn_owner", "service_provider", "trainer"].forEach((id) =>
    expect(screen.getByTestId(`role-card-${id}`)).toBeInTheDocument());
  expect(screen.getByTestId("join-every-way")).toBeInTheDocument();
  expect(screen.getByTestId("landing-join")).toHaveTextContent("Staff accounts remain invitation-based.");
});

test("the home page's hero logo has a name for screen readers and can be paused", async () => {
  page(<HeroLogo />);
  expect(screen.getByRole("img", { name: "EquineSync. Every Horse. Every Task. In Sync." })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Pause the logo animation" }));
  expect(screen.getByTestId("hero-logo")).toHaveClass("is-paused");
  await userEvent.click(screen.getByRole("button", { name: "Play the logo animation" }));
  expect(screen.getByTestId("hero-logo")).not.toHaveClass("is-paused");
});

test("the home page's story highlights are the founder's own sentences, with no photos", () => {
  page(<StoryTeaser />);
  const story = FOUNDER_STORY.paragraphs.join(" ");
  const teaser = screen.getByTestId("landing-story-teaser");
  for (const line of FOUNDER_STORY.highlights) {
    expect(story).toContain(line);
    expect(within(teaser).getByText(line)).toBeInTheDocument();
  }
  expect(within(teaser).queryByRole("img")).not.toBeInTheDocument();
  expect(screen.getByTestId("story-teaser-link")).toHaveAttribute("href", "/our-story");
});

test("the hero logo sets its tagline as three lines, with In Sync. set apart", () => {
  page(<HeroLogo />);
  const lines = screen.getByTestId("hero-logo").querySelectorAll(".es-hero-tagline > span");
  expect([...lines].map((line) => line.textContent)).toEqual(["Every Horse.", "Every Task.", "In Sync."]);
  expect([...lines].map((line) => line.classList.contains("es-hero-tagline-sync"))).toEqual([false, false, true]);
});

test("the hero logo's key names everyone the coloured lights stand for", () => {
  page(<HeroLogo />);
  const key = within(screen.getByTestId("hero-logo-key"));
  expect(key.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Owners", "Riders", "Barns", "Trainers", "Care providers"]);
});
