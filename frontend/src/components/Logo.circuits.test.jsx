// Logos inside the signed-in app wear the person's look; every other logo keeps the brand's own purple lines.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Logo } from "./Logo";
import { BrandLoader } from "./BrandLoader";
import { LookContext } from "../lib/looks";

const draw = (props) => render(<MemoryRouter><Logo {...props} /></MemoryRouter>).container;
const horse = (root) => root.querySelector("img").getAttribute("src");

test("each look has its own horse, and lilac and the public site share the brand's", () => {
  const [plain, lilac, blue, lagoon] = [{}, { circuits: "lilac" }, { circuits: "blue-grey" }, { circuits: "lagoon" }].map((p) => horse(draw(p)));
  expect(lilac).toBe(plain);
  expect(new Set([plain, blue, lagoon]).size).toBe(3);
  expect(screen.getAllByText("Sync").map((el) => el.style.color)).toEqual(
    ["rgb(110, 90, 153)", "rgb(110, 90, 153)", "rgb(58, 103, 136)", "rgb(58, 107, 108)"]);
});

test("the loading mark wears the look on screen, and the brand's own lines outside the app", () => {
  const loader = (look) => horse(render(
    <MemoryRouter><LookContext.Provider value={look}><BrandLoader /></LookContext.Provider></MemoryRouter>).container);
  const [outside, lilac, blue, lagoon] = [null, "lilac", "blue-grey", "lagoon"].map(loader);
  expect(lilac).toBe(outside);
  expect(new Set([outside, blue, lagoon]).size).toBe(3);
});
