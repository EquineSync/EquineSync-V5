// The signed-in menu's logo wears the person's look; every other logo keeps the brand's own lilac lines.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Logo } from "./Logo";

const draw = (props) => render(<MemoryRouter><Logo {...props} /></MemoryRouter>).container;
const horse = (root) => root.querySelector("img").getAttribute("src");

test("each look has its own horse, and lilac and the public site share the brand's", () => {
  const [plain, lilac, blue, lagoon] = [{}, { circuits: "lilac" }, { circuits: "blue-grey" }, { circuits: "lagoon" }].map((p) => horse(draw(p)));
  expect(lilac).toBe(plain);
  expect(new Set([plain, blue, lagoon]).size).toBe(3);
  expect(screen.getAllByText("Sync").map((el) => el.style.color)).toEqual(
    ["rgb(110, 90, 153)", "rgb(110, 90, 153)", "rgb(58, 103, 136)", "rgb(58, 107, 108)"]);
});
