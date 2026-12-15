// Jest setup for React component tests (CRA loads this file before each
// test file). Adds the jest-dom matchers and the two Web APIs react-router
// v7 expects that Jest 27's jsdom environment does not provide.
import { TextDecoder, TextEncoder } from "util";
import "@testing-library/jest-dom";

if (typeof globalThis.TextEncoder === "undefined") globalThis.TextEncoder = TextEncoder;
if (typeof globalThis.TextDecoder === "undefined") globalThis.TextDecoder = TextDecoder;

// FF-01-R004: the search query kept for a return lives as long as the page does. In a browser that is one
// page; in a test file it would carry from one test to the next, so each test ends without one.
afterEach(() => {
  try { require("./lib/searchReturn").forgetSearchForReturn(); } catch { /* a test's own module mocks */ }
});
