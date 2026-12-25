import fs from "fs";
import path from "path";
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import PressPage from "./PressPage";
import { PRESS } from "../lib/pressContent";

jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const PUBLIC = path.resolve(__dirname, "../../public");
const COPY_FILE = path.resolve(__dirname, "../../../docs/brand/marketing/copy/launch-materials.md");

const show = () => render(<MemoryRouter initialEntries={["/press"]}><PressPage /></MemoryRouter>);

beforeEach(() => {
  window.scrollTo = jest.fn();
});

test("the page names itself and carries the press sheet's words", () => {
  show();
  expect(document.title).toBe("Press | EquineSync");
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(PRESS.headline);
  const page = screen.getByTestId("press-page");
  [PRESS.oneLine, PRESS.whatItIs.text, PRESS.whoItIsFor.text, PRESS.about.text, PRESS.facts.text].forEach((text) =>
    expect(page).toHaveTextContent(text));
  PRESS.apart.points.forEach(([lead, rest]) => expect(page).toHaveTextContent(`${lead} ${rest}`));
});

test("no placeholder reaches the public page", () => {
  show();
  expect(screen.getByTestId("press-page").textContent).not.toMatch(/\[|\]/);
});

test("every logo download is a file the site serves", () => {
  show();
  const cards = screen.getAllByTestId("press-logo");
  expect(cards).toHaveLength(PRESS.logos.files.length);
  PRESS.logos.files.forEach((file) => {
    [file.svg, file.png].forEach((href) => expect(fs.existsSync(path.join(PUBLIC, href))).toBe(true));
  });
  cards.forEach((card) => within(card).getAllByRole("link").forEach((link) => expect(link).toHaveAttribute("download")));
});

test("the press address is a mail link", () => {
  show();
  expect(within(screen.getByTestId("press-contact")).getByRole("link")).toHaveAttribute("href", "mailto:press@equine-sync.com");
});

test("the About paragraph can be copied", async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.assign(navigator, { clipboard: { writeText } });
  show();
  await userEvent.click(screen.getByTestId("press-copy-about"));
  expect(writeText).toHaveBeenCalledWith(PRESS.about.text);
  expect(await screen.findByText("Copied")).toBeInTheDocument();
});

test("a copy that fails says so, and the line goes once a copy works", async () => {
  const writeText = jest.fn().mockRejectedValueOnce(new Error("denied")).mockResolvedValue(undefined);
  Object.assign(navigator, { clipboard: { writeText } });
  show();
  expect(screen.queryByRole("alert")).toBeNull();
  await userEvent.click(screen.getByTestId("press-copy-about"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't copy. Select the text above instead.");
  expect(screen.getByTestId("press-copy-about")).toHaveTextContent("Copy Text");
  await userEvent.click(screen.getByTestId("press-copy-about"));
  expect(await screen.findByText("Copied")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

// The approved copy lives in the launch materials; once that file is on this
// branch, every sentence here must appear in it word for word.
(fs.existsSync(COPY_FILE) ? test : test.skip)("every sentence is in the approved press sheet", () => {
  const doc = fs.readFileSync(COPY_FILE, "utf8");
  const section = doc.slice(doc.indexOf("## 3. Press and partner sheet"), doc.indexOf("## Decisions"));
  const words = section.replace(/^\s*>\s?/gm, "").replace(/\*\*|`/g, "").replace(/\s+/g, " ");
  [PRESS.headline, PRESS.oneLine, PRESS.whatItIs.text, PRESS.whoItIsFor.text, PRESS.about.text, PRESS.facts.text, PRESS.contact.email,
    ...PRESS.apart.points.flat()].forEach((text) => expect(words).toContain(text));
});
