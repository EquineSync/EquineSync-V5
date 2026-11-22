// FF-06-R009: a link to a section of a page (#care-history, #passport) lands on it, and stays on it while panels above
// it are still loading, until the person scrolls themselves. Care's #1612 is what a single scroll on load gets wrong.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter } from "react-router-dom";
import useHashLanding from "./useHashLanding";

let top;
let scrolls;
function Page({ ready = true, ids = ["care-history"] }) {
  useHashLanding(ready, ids);
  return <>
    <Link to="/owner/horses/h1#care-history">View recent care activity</Link>
    <section id="somewhere-else">Elsewhere</section>
    <section id="care-history">History</section>
  </>;
}
const mount = (entry, props) => render(<MemoryRouter initialEntries={[entry]}><Page {...props} /></MemoryRouter>);

beforeEach(() => {
  jest.useFakeTimers();
  top = 900;
  scrolls = 0;
  // jsdom lays nothing out: the section's top is whatever these tests say, and a scroll brings it to the top.
  Element.prototype.getBoundingClientRect = function rect() { return { top, bottom: top + 10, left: 0, right: 0, width: 0, height: 10 }; };
  Element.prototype.scrollIntoView = function scroll() { scrolls += 1; top = 0; };
});
afterEach(() => { jest.useRealTimers(); });

test("it lands on the section the link names once the page is ready", () => {
  const { rerender } = render(<MemoryRouter initialEntries={["/owner/horses/h1#care-history"]}><Page ready={false} /></MemoryRouter>);
  expect(scrolls).toBe(0);
  rerender(<MemoryRouter initialEntries={["/owner/horses/h1#care-history"]}><Page ready /></MemoryRouter>);
  expect(scrolls).toBe(1);
  expect(top).toBe(0);
});

test("content that loads above it afterwards doesn't push it off screen", () => {
  mount("/owner/horses/h1#care-history");
  expect(scrolls).toBe(1);
  top = 1110;   // a panel above finished loading and the section moved down
  act(() => { jest.advanceTimersByTime(200); });
  expect(scrolls).toBe(2);
  expect(top).toBe(0);
});

test("once the person scrolls, it leaves the page where they put it", () => {
  mount("/owner/horses/h1#care-history");
  fireEvent.wheel(window);
  top = 1110;
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scrolls).toBe(1);
});

test("a scroll that sends no input events (a screen reader's, say) is not pulled back", () => {
  mount("/owner/horses/h1#care-history");
  Object.defineProperty(window, "scrollY", { value: 800, configurable: true });
  top = -800;   // the page moved, the section didn't move within it
  act(() => { jest.advanceTimersByTime(600); });
  expect(scrolls).toBe(1);
  top = -500;   // then a panel above grows: the person scrolled away, so they stay where they are
  act(() => { jest.advanceTimersByTime(600); });
  expect(scrolls).toBe(1);
  Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
});

test("it stops holding the section once the page has had time to settle", () => {
  mount("/owner/horses/h1#care-history");
  act(() => { jest.advanceTimersByTime(5000); });
  top = 1110;
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scrolls).toBe(1);
});

test("an address naming another part of the page, or none, changes nothing", () => {
  mount("/owner/horses/h1#somewhere-else");   // on the page, but not one of the sections this page lands on
  mount("/owner/horses/h1");
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scrolls).toBe(0);
});

test("following the same link again after scrolling away lands again", () => {
  mount("/owner/horses/h1#care-history");
  expect(scrolls).toBe(1);
  fireEvent.wheel(window);
  top = 2400;   // the person scrolled away
  fireEvent.click(screen.getByText("View recent care activity"));
  expect(scrolls).toBe(2);
  expect(top).toBe(0);
});
