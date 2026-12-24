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


// FF-09-R009: while the hold runs, the browser's scroll anchoring is off, so panels growing above the section can't move
// the scroll position by themselves (which the hold would take for the person scrolling, and end). Each element's own
// inline value comes back when the hold ends. jsdom does no anchoring: the staging walk is the real proof.
describe("scroll anchoring while it holds the section", () => {
  function InMain({ anchor }) {
    useHashLanding(true, ["care-history"]);
    return <main data-testid="main" style={{ overflowY: "auto", ...(anchor ? { overflowAnchor: anchor } : {}) }}>
      <section id="somewhere-else">Elsewhere</section>
      <section id="care-history">History</section>
    </main>;
  }
  const inMain = (anchor) => render(<MemoryRouter initialEntries={["/owner/horses/h1#care-history"]}><InMain anchor={anchor} /></MemoryRouter>);
  const page = () => [document.documentElement, document.body];
  afterEach(() => { page().forEach((node) => { node.style.overflowAnchor = ""; }); });

  test("anchoring is off on the page itself while it holds", () => {
    mount("/owner/horses/h1#care-history");
    page().forEach((node) => expect(node.style.overflowAnchor).toBe("none"));
  });

  test("anchoring is off on the scrolling container the section is in while it holds", () => {
    inMain("auto");
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
  });

  test("each element's earlier value is back once the hold ends by itself", () => {
    document.body.style.overflowAnchor = "auto";
    inMain("auto");
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    expect(document.body.style.overflowAnchor).toBe("none");
    act(() => { jest.advanceTimersByTime(5000); });
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("auto");
    expect(document.body.style.overflowAnchor).toBe("auto");
    expect(document.documentElement.style.overflowAnchor || "").toBe("");
  });

  test("landing again while it holds keeps the earlier value, not its own", () => {
    inMain("auto");
    top = 1110;   // a panel above finished loading: it lands again
    act(() => { jest.advanceTimersByTime(200); });
    expect(scrolls).toBe(2);
    act(() => { jest.advanceTimersByTime(5000); });
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("auto");
  });

  test("the earlier value is back once the person scrolls", () => {
    inMain("auto");
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    fireEvent.wheel(window);
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("auto");
    page().forEach((node) => expect(node.style.overflowAnchor || "").toBe(""));
  });

  test("the earlier value is back once a scroll it didn't make ends the hold", () => {
    inMain();
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    Object.defineProperty(window, "scrollY", { value: 800, configurable: true });
    top = -800;
    act(() => { jest.advanceTimersByTime(600); });
    expect(screen.getByTestId("main").style.overflowAnchor || "").toBe("");
    page().forEach((node) => expect(node.style.overflowAnchor || "").toBe(""));
    Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
  });

  test("the earlier value is back when the page closes during the hold", () => {
    const { unmount } = mount("/owner/horses/h1#care-history");
    page().forEach((node) => expect(node.style.overflowAnchor).toBe("none"));
    unmount();
    page().forEach((node) => expect(node.style.overflowAnchor || "").toBe(""));
  });

  describe("in a container that scrolls", () => {
    // jsdom lays nothing out, so nothing scrolls: here the app's <main> holds more than it shows.
    const sizes = ["scrollHeight", "clientHeight"];
    const kept = sizes.map((name) => Object.getOwnPropertyDescriptor(HTMLElement.prototype, name));
    beforeEach(() => {
      Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get() { return this.dataset?.testid === "main" ? 2000 : 0; } });
      Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get() { return this.dataset?.testid === "main" ? 500 : 0; } });
    });
    afterEach(() => {
      sizes.forEach((name, i) => (kept[i] ? Object.defineProperty(HTMLElement.prototype, name, kept[i]) : delete HTMLElement.prototype[name]));
    });

    test("anchoring stays off while the container isn't scrolled by anyone else", () => {
      inMain("auto");
      act(() => { jest.advanceTimersByTime(600); });
      expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    });

    test("a scroll of the container it didn't make ends the hold, and the earlier value is back", () => {
      inMain("auto");
      const main = screen.getByTestId("main");
      expect(main.style.overflowAnchor).toBe("none");
      Object.defineProperty(main, "scrollTop", { value: 800, configurable: true });   // the container moved, not the window
      act(() => { jest.advanceTimersByTime(200); });
      expect(main.style.overflowAnchor).toBe("auto");
      top = 1110;   // a panel above grows after: the person scrolled away, so it isn't pulled back
      act(() => { jest.advanceTimersByTime(600); });
      expect(scrolls).toBe(1);
    });
  });

  test("following the link again while it holds lands again, and the earlier value is still the one restored", () => {
    function Linked() {
      useHashLanding(true, ["care-history"]);
      return <main data-testid="main" style={{ overflowY: "auto", overflowAnchor: "auto" }}>
        <Link to="/owner/horses/h1#care-history">View recent care activity</Link>
        <section id="care-history">History</section>
      </main>;
    }
    render(<MemoryRouter initialEntries={["/owner/horses/h1#care-history"]}><Linked /></MemoryRouter>);
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    top = 2400;
    fireEvent.click(screen.getByText("View recent care activity"));   // a new landing: the old hold ends, a new one starts
    expect(scrolls).toBe(2);
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("none");
    act(() => { jest.advanceTimersByTime(5000); });
    expect(screen.getByTestId("main").style.overflowAnchor).toBe("auto");
  });

  test("an address naming no section of the page leaves anchoring alone", () => {
    mount("/owner/horses/h1#somewhere-else");
    page().forEach((node) => expect(node.style.overflowAnchor || "").toBe(""));
  });
});
