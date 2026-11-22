// FF-06-R009: a link to a section of a page (#care-history, #passport) lands on it, and stays on it while panels above
// it are still loading, until the person scrolls themselves. Care's #1612 is what a single scroll on load gets wrong.
import React from "react";
import { act, fireEvent, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import useHashLanding from "./useHashLanding";

let top;
let scrolls;
function Page({ ready = true, ids = ["care-history"] }) {
  useHashLanding(ready, ids);
  return <section id="care-history">History</section>;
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

test("it stops holding the section once the page has had time to settle", () => {
  mount("/owner/horses/h1#care-history");
  act(() => { jest.advanceTimersByTime(5000); });
  top = 1110;
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scrolls).toBe(1);
});

test("an address without one of the page's sections changes nothing", () => {
  mount("/owner/horses/h1#somewhere-else");
  mount("/owner/horses/h1");
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scrolls).toBe(0);
});
