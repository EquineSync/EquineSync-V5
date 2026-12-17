// Jest setup for React component tests (CRA loads this file before each
// test file). Adds the jest-dom matchers and the two Web APIs react-router
// v7 expects that Jest 27's jsdom environment does not provide.
import { TextDecoder, TextEncoder } from "util";
import "@testing-library/jest-dom";
import { configure } from "@testing-library/dom";

if (typeof globalThis.TextEncoder === "undefined") globalThis.TextEncoder = TextEncoder;
if (typeof globalThis.TextDecoder === "undefined") globalThis.TextDecoder = TextDecoder;

// A busy CI runner can take longer than Testing Library's default 1 s to draw a screen that is right, so a
// wait (waitFor, findBy) gives up only after 5 s. Jest's limit for a test sits above that, so a wait that does
// fail still says what it couldn't find instead of "Exceeded timeout"; a file that sets its own limit keeps it.
// `configure` comes from the DOM package, which registers no hooks, so cleanup between tests is unchanged.
configure({ asyncUtilTimeout: 5000 });
jest.setTimeout(15000);

// FF-01-R004: the search query kept for a return lives as long as the page does. In a browser that is one
// page; in a test file it would carry from one test to the next, so each test ends without one.
afterEach(() => {
  try { require("./lib/searchReturn").forgetSearchForReturn(); } catch { /* a test's own module mocks */ }
});
