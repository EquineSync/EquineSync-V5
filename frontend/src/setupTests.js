// Jest setup for React component tests (CRA loads this file before each
// test file). Adds the jest-dom matchers and the two Web APIs react-router
// v7 expects that Jest 27's jsdom environment does not provide.
import { TextDecoder, TextEncoder } from "util";
import "@testing-library/jest-dom";

if (typeof globalThis.TextEncoder === "undefined") globalThis.TextEncoder = TextEncoder;
if (typeof globalThis.TextDecoder === "undefined") globalThis.TextDecoder = TextDecoder;
