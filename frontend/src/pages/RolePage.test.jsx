import React from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import RolePage from "./RolePage";
import { RoleSwitcher } from "../components/landing/RoleShowcase";
import { LandingShowcase } from "../components/landing/LandingSections";
import { ROLE_CAPTURES } from "../components/landing/roleCaptures";
import { ROLES, ROLE_ORDER } from "../lib/roleShowcaseContent";

jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

beforeEach(() => {
  window.matchMedia = jest.fn().mockImplementation((query) => ({
    matches: false, media: query, addEventListener: jest.fn(), removeEventListener: jest.fn(),
  }));
  window.scrollTo = jest.fn();
});

const switcher = () => render(<MemoryRouter><RoleSwitcher /></MemoryRouter>);
const tab = (id) => screen.getByRole("tab", { name: ROLES[id].tab });
// "/" stands in for the landing page: a marker that says where the reader
// landed, and the role switcher the page carries.
const Where = () => { const { pathname, hash } = useLocation(); return <div data-testid="home">{pathname + hash}</div>; };
const at = (path) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/" element={<><Where /><RoleSwitcher /></>} />
      <Route path="/for/:role" element={<RolePage />} />
    </Routes>
  </MemoryRouter>,
);
const chosenTab = () => screen.getByRole("tab", { selected: true });

describe("the role switcher", () => {
  test("lists every role as a tab, in order, with the first chosen", () => {
    switcher();
    const list = screen.getByRole("tablist", { name: "Choose your role" });
    const tabs = within(list).getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(ROLE_ORDER.map((id) => ROLES[id].tab));
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    tabs.slice(1).forEach((t) => expect(t).toHaveAttribute("aria-selected", "false"));
  });

  test("is one tab stop: only the chosen tab is in the tab order", () => {
    switcher();
    expect(tab("barns")).toHaveAttribute("tabindex", "0");
    ["trainers", "owners", "riders", "providers"].forEach((id) => expect(tab(id)).toHaveAttribute("tabindex", "-1"));
  });

  test("each tab names its panel, and each panel names its tab", () => {
    switcher();
    ROLE_ORDER.forEach((id) => {
      const panelId = tab(id).getAttribute("aria-controls");
      const panel = document.getElementById(panelId);
      expect(panel).toHaveAttribute("role", "tabpanel");
      expect(panel).toHaveAttribute("aria-labelledby", tab(id).id);
    });
  });

  test("shows only the chosen role's panel", () => {
    switcher();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", "role-panel-barns");
    expect(screen.getByTestId("role-panel-trainers")).not.toBeVisible();
    fireEvent.click(tab("providers"));
    expect(tab("providers")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", "role-panel-providers");
    expect(screen.getByRole("tabpanel")).toHaveTextContent(ROLES.providers.switcher.title);
  });

  test("the arrow keys move to the next and previous role, wrapping at the ends, and focus follows", () => {
    switcher();
    tab("barns").focus();
    fireEvent.keyDown(tab("barns"), { key: "ArrowRight" });
    expect(tab("trainers")).toHaveAttribute("aria-selected", "true");
    expect(tab("trainers")).toHaveFocus();
    expect(tab("trainers")).toHaveAttribute("tabindex", "0");
    expect(tab("barns")).toHaveAttribute("tabindex", "-1");

    fireEvent.keyDown(tab("trainers"), { key: "ArrowLeft" });
    fireEvent.keyDown(tab("barns"), { key: "ArrowLeft" });
    expect(tab("providers")).toHaveAttribute("aria-selected", "true");
    expect(tab("providers")).toHaveFocus();

    fireEvent.keyDown(tab("providers"), { key: "ArrowRight" });
    expect(tab("barns")).toHaveAttribute("aria-selected", "true");
    expect(tab("barns")).toHaveFocus();
  });

  test("Home and End jump to the first and last role; other keys do nothing", () => {
    switcher();
    fireEvent.keyDown(tab("barns"), { key: "End" });
    expect(tab("providers")).toHaveFocus();
    fireEvent.keyDown(tab("providers"), { key: "Home" });
    expect(tab("barns")).toHaveFocus();
    fireEvent.keyDown(tab("barns"), { key: "ArrowDown" });
    expect(tab("barns")).toHaveAttribute("aria-selected", "true");
  });

  test("a role with a page links to it; every role links to its own sign-up", () => {
    switcher();
    ROLE_ORDER.forEach((id) => {
      fireEvent.click(tab(id));
      const panel = screen.getByRole("tabpanel");
      expect(within(panel).getByRole("link", { name: ROLES[id].join })).toHaveAttribute("href", ROLES[id].signup);
      const more = within(panel).queryByTestId(`role-page-link-${id}`);
      if (ROLES[id].page) expect(more).toHaveAttribute("href", ROLES[id].path);
      else expect(more).toBeNull();
    });
  });

  test("opens on the role a link names, and on the first role otherwise", () => {
    render(<MemoryRouter initialEntries={[{ pathname: "/", state: { role: "providers" } }]}><RoleSwitcher /></MemoryRouter>);
    expect(chosenTab()).toHaveTextContent(ROLES.providers.tab);
    expect(screen.getByRole("tabpanel")).toHaveAttribute("id", "role-panel-providers");
  });

  test("ignores a named role it does not know", () => {
    render(<MemoryRouter initialEntries={[{ pathname: "/", state: { role: "constructor" } }]}><RoleSwitcher /></MemoryRouter>);
    expect(chosenTab()).toHaveTextContent(ROLES.barns.tab);
  });

  test("on the landing page, the switcher's loops and the showcase's loops each have their own Pause name", () => {
    // The landing page carries both; the Owners tab shows the same capture as the showcase.
    render(<MemoryRouter><LandingShowcase /><RoleSwitcher /></MemoryRouter>);
    fireEvent.click(tab("owners"));
    const names = screen.getAllByTestId("landing-capture-toggle").map((button) => button.getAttribute("aria-label"));
    expect(names.length).toBeGreaterThan(3);
    expect(new Set(names).size).toBe(names.length);
  });

  test("every capture in the switcher is described and says it is a sample barn", () => {
    switcher();
    ROLE_ORDER.forEach((id) => {
      fireEvent.click(tab(id));
      const panel = screen.getByRole("tabpanel");
      within(panel).queryAllByRole("img").forEach((img) => expect(img.getAttribute("alt").length).toBeGreaterThan(40));
      if (ROLES[id].switcher.capture) expect(panel).toHaveTextContent("Sample barn.");
    });
  });
});

const WITH_PAGES = ROLE_ORDER.filter((id) => ROLES[id].page);
const text = (parts) => parts.join("");
// Every role has a page now; a role added later may not. The page-less path is
// kept working by taking one role's page away for the length of a test.
const withoutPage = (id, run) => {
  const { page } = ROLES[id];
  delete ROLES[id].page;
  try { run(); } finally { ROLES[id].page = page; }
};

describe("a role page", () => {
  test("every role has its page", () => {
    expect(WITH_PAGES).toEqual(ROLE_ORDER);
  });

  test.each(WITH_PAGES)("/for/%s leads with its own headline and says its screens are a sample barn", (id) => {
    at(ROLES[id].path);
    expect(screen.getByTestId(`role-page-${id}`)).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(text(ROLES[id].page.title));
    expect(screen.getByTestId("role-page-functions")).toHaveTextContent("showing a sample barn. The people and horses are not real.");
    expect(ROLES[id].page.captureCaption).toMatch(/Sample barn\.$/);
  });

  test.each(WITH_PAGES)("/for/%s shows every function with its captures, each one described, under a level-2 heading", (id) => {
    at(ROLES[id].path);
    ROLES[id].page.rows.forEach((row) => {
      const section = screen.getByTestId(`role-row-${row.id}`);
      expect(within(section).getByRole("heading", { level: 2 })).toHaveTextContent(row.title);
      row.points.forEach((point) => expect(section).toHaveTextContent(point));
      expect(within(section).getAllByRole("img")).toHaveLength(row.captures.length);
      within(section).getAllByRole("img").forEach((img) => expect(img.getAttribute("alt").length).toBeGreaterThan(40));
    });
  });

  test.each(WITH_PAGES)("/for/%s lists everything else for the role, and closes on its own line", (id) => {
    at(ROLES[id].path);
    const more = screen.getByTestId("role-page-more");
    ROLES[id].page.more.groups.forEach((group) => group.points.forEach((point) => expect(more).toHaveTextContent(point)));
    // By text, not accessible name: the name computation puts a space where the <em> meets a full stop.
    const headings = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(headings).toContain(text(ROLES[id].page.othersTitle));
  });

  test.each(WITH_PAGES)("every loop on /for/%s has its own pause button name", (id) => {
    at(ROLES[id].path);
    // One Pause button for each capture the page names that has a loop, so a page whose loops go missing fails here.
    const { page } = ROLES[id];
    const keys = [page.capture, ...page.rows.flatMap((row) => row.captures.map((capture) => capture.key))];
    const loops = keys.filter((key) => ROLE_CAPTURES[key].clip).length;
    const names = screen.queryAllByTestId("landing-capture-toggle").map((button) => button.getAttribute("aria-label"));
    expect(names).toHaveLength(loops);
    expect(new Set(names).size).toBe(names.length);
    names.forEach((name) => expect(name).toMatch(/^Pause animation: /));
  });

  test("closes on its own headline, or on the general one when it names none", () => {
    at("/for/barns");
    const closing = () => screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(closing()).toContain(ROLES.barns.page.othersTitle.join(""));
    const own = ROLES.barns.page.othersTitle;
    delete ROLES.barns.page.othersTitle;
    try {
      cleanup();
      at("/for/barns");
      expect(closing()).toContain("Everyone who cares for a horse sees their part.");
    } finally {
      ROLES.barns.page.othersTitle = own;
    }
  });

  test("every capture a page or tab names exists", () => {
    const keys = ROLE_ORDER.flatMap((id) => {
      const { switcher, page } = ROLES[id];
      return [switcher.capture, page?.capture, ...(page?.rows || []).flatMap((row) => row.captures.map((c) => c.key))].filter(Boolean);
    });
    keys.forEach((key) => expect(ROLE_CAPTURES).toHaveProperty(key));
  });

  test("names itself in the browser tab, and gives the old title back on leaving", () => {
    document.title = "Before";
    const view = at("/for/barns");
    expect(document.title).toBe("EquineSync for barn owners and managers");
    view.unmount();
    expect(document.title).toBe("Before");
  });

  test("links each other role to its own address, which a copied link or a new tab keeps", () => {
    at("/for/barns");
    const others = screen.getByTestId("role-page-other-roles");
    ROLE_ORDER.filter((id) => id !== "barns").forEach((id) => {
      expect(within(others).getByRole("link", { name: ROLES[id].who })).toHaveAttribute("href", ROLES[id].path);
    });
  });

  test("a role without a page, followed from that list, opens the landing page's switcher on that role", () => {
    withoutPage("providers", () => {
      at("/for/barns");
      const link = within(screen.getByTestId("role-page-other-roles")).getByRole("link", { name: ROLES.providers.who });
      expect(link).toHaveAttribute("href", ROLES.providers.path);
      fireEvent.click(link);
      expect(screen.getByTestId("home")).toHaveTextContent("/#for-your-role");
      expect(chosenTab()).toHaveTextContent(ROLES.providers.tab);
    });
  });

  test.each(WITH_PAGES)("/for/%s joins as the page's own role", (id) => {
    at(ROLES[id].path);
    expect(screen.getByTestId("role-page-join")).toHaveAttribute("href", ROLES[id].signup);
  });

  test("an unknown role goes to the top of the landing page", () => {
    at("/for/horses");
    expect(screen.getByTestId("home")).toHaveTextContent(/^\/$/);
    expect(chosenTab()).toHaveTextContent(ROLES.barns.tab);
  });

  test("a name that is not one of our roles, even a built-in object key, finds no role", () => {
    at("/for/constructor");
    expect(screen.getByTestId("home")).toHaveTextContent(/^\/$/);
  });

  test("a role with no page opens the landing page's switcher on that role", () => {
    withoutPage("riders", () => {
      at("/for/riders");
      expect(screen.getByTestId("home")).toHaveTextContent("/#for-your-role");
      expect(chosenTab()).toHaveTextContent(ROLES.riders.tab);
    });
  });

  test("starts at the top of the page", () => {
    at("/for/barns");
    expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
  });
});
