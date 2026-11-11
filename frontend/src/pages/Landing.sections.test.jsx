import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import {
  LandingDifferences, LandingFeatures, LandingFounderNote, LandingPrinciples, LandingShowcase,
} from "../components/landing/LandingSections";
import { PhoneFrame } from "../components/landing/DeviceFrame";
import OurStory from "./OurStory";
import { DIFFERENCES, FEATURE_GROUPS, FOUNDER_STORY, PRINCIPLES } from "../lib/landingContent";

jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const motion = (reduce) => {
  window.matchMedia = jest.fn().mockImplementation((query) => ({
    matches: reduce && query.includes("reduce"), media: query, addEventListener: jest.fn(), removeEventListener: jest.fn(),
  }));
};
const page = (node) => render(<MemoryRouter>{node}</MemoryRouter>);

beforeEach(() => { motion(false); window.scrollTo = jest.fn(); });

test("the four principles are stated in the founder's order", () => {
  page(<LandingPrinciples />);
  const titles = within(screen.getByTestId("landing-principles")).getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
  expect(titles).toEqual([
    "The horse comes first.",
    "Owners and barns read the same record.",
    "The horse's story stays intact.",
    "Built for real barn life.",
  ]);
  expect(PRINCIPLES).toHaveLength(4);
});

test("every difference sets what usually happens beside what EquineSync does", () => {
  page(<LandingDifferences />);
  DIFFERENCES.forEach((row) => {
    const cell = screen.getByTestId(`landing-difference-${row.id}`);
    expect(cell).toHaveTextContent(row.usual);
    expect(cell).toHaveTextContent(row.here);
  });
});

test("all ten feature groups are listed with their points", () => {
  page(<LandingFeatures />);
  expect(FEATURE_GROUPS).toHaveLength(10);
  FEATURE_GROUPS.forEach((group) => {
    const card = screen.getByTestId(`landing-feature-${group.id}`);
    group.points.forEach((point) => expect(card).toHaveTextContent(point));
  });
});

test("the showcase says its screens are a sample barn, and every capture is described", () => {
  page(<LandingShowcase />);
  expect(screen.getByTestId("landing-showcase")).toHaveTextContent("showing a sample barn. The people and horses are not real.");
  const captures = screen.getAllByRole("img");
  expect(captures).toHaveLength(4);
  captures.forEach((img) => expect(img.getAttribute("alt").length).toBeGreaterThan(40));
});

test("a reader who asks for reduced motion gets the still, not the loop", () => {
  motion(true);
  render(<PhoneFrame clip="loop.webp" still="still.jpg" stillWebp="still.webp" alt="A capture" />);
  const img = screen.getByRole("img");
  expect(img).toHaveAttribute("data-capture", "still");
  expect(img).toHaveAttribute("src", "still.jpg");
});

test("without that preference the loop plays", () => {
  render(<PhoneFrame clip="loop.webp" still="still.jpg" alt="A capture" />);
  expect(screen.getByRole("img")).toHaveAttribute("src", "loop.webp");
});

test("the founder note links to the story page", () => {
  page(<LandingFounderNote />);
  expect(screen.getByTestId("landing-our-story-link")).toHaveAttribute("href", "/our-story");
});

test("the story page tells the story, restates the principles and signs off", () => {
  page(<OurStory />);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Three horses, and almost no history.");
  FOUNDER_STORY.sections.forEach((section) => {
    expect(screen.getByRole("heading", { level: 2, name: section.heading })).toBeInTheDocument();
    section.paragraphs.forEach((paragraph) => expect(screen.getByText(paragraph)).toBeInTheDocument());
  });
  PRINCIPLES.forEach((principle) => expect(screen.getByTestId(`story-principle-${principle.id}`)).toHaveTextContent(principle.title));
  expect(screen.getByTestId("story-signature")).toHaveTextContent("Founder, EquineSync");
  expect(screen.getByTestId("story-join-cta")).toHaveAttribute("href", "/enroll");
  expect(document.title).toBe("Our story | EquineSync");
});
