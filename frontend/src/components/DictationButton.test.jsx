// FF-48-R002: deliberate-start dictation; nothing is kept or sent without the person.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { registerPlugin } from "@capacitor/core";
import { nativePlatform } from "../lib/nativeShell";
import { api } from "../lib/api";
import DictationButton from "./DictationButton";

jest.mock("@capacitor/core", () => ({ registerPlugin: jest.fn() }));
jest.mock("../lib/nativeShell", () => ({ nativePlatform: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

let emit = null;
const plugin = { availability: jest.fn(), start: jest.fn(), stop: jest.fn(), cancel: jest.fn(), addListener: jest.fn() };
const remove = jest.fn();

beforeEach(() => {
  // CRA's jest resets mock implementations before each test; set them here.
  registerPlugin.mockImplementation(() => plugin);
  nativePlatform.mockReturnValue("ios");
  api.get.mockResolvedValue({ data: { enabled: true } });
  plugin.availability.mockResolvedValue({ available: true, maxSeconds: 300 });
  plugin.addListener.mockImplementation((name, callback) => { emit = callback; return Promise.resolve({ remove }); });
  plugin.start.mockImplementation(({ captureId }) => { emit({ type: "listening", captureId }); return Promise.resolve({ listening: true }); });
  plugin.stop.mockResolvedValue({ text: "Two bags of feed", segments: ["Two bags of feed"], interrupted: false });
  plugin.cancel.mockResolvedValue({ cancelled: true });
});
afterEach(() => jest.clearAllMocks());

test("renders nothing on the web, with the switch off, or where the device cannot", async () => {
  nativePlatform.mockReturnValue("web");
  const web = render(<DictationButton onText={jest.fn()} />);
  await waitFor(() => expect(web.container).toBeEmptyDOMElement());
  expect(plugin.availability).not.toHaveBeenCalled();
  web.unmount();
  nativePlatform.mockReturnValue("ios");
  api.get.mockRejectedValue({ response: { status: 404 } });
  const off = render(<DictationButton onText={jest.fn()} />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/voice-capture"));
  expect(off.container).toBeEmptyDOMElement();
  // Even with the switch off, a capture left by an earlier page is cancelled.
  expect(plugin.cancel).toHaveBeenCalledWith({});
  off.unmount();
  api.get.mockResolvedValue({ data: { enabled: true } });
  plugin.availability.mockResolvedValue({ available: false, reason: "ios_version" });
  const old = render(<DictationButton onText={jest.fn()} />);
  await waitFor(() => expect(plugin.availability).toHaveBeenCalled());
  expect(old.container).toBeEmptyDOMElement();
});

test("listening is shown while it lasts and Stop puts the words in the box", async () => {
  const onText = jest.fn();
  render(<DictationButton onText={onText} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  expect(await screen.findByTestId("dictation-active")).toHaveTextContent("Listening on this iPhone");
  const captureId = plugin.start.mock.calls[0][0].captureId;
  act(() => emit({ type: "segment", captureId, index: 0, text: "Two bags" }));
  act(() => emit({ type: "partial", captureId, text: "of feed" }));
  expect(screen.getByTestId("dictation-heard")).toHaveTextContent("Two bags of feed");
  act(() => emit({ type: "partial", captureId: "dict-someone-else", text: "not ours" }));
  expect(screen.getByTestId("dictation-heard")).not.toHaveTextContent("not ours");
  fireEvent.click(screen.getByTestId("dictation-stop"));
  await waitFor(() => expect(onText).toHaveBeenCalledWith("Two bags of feed"));
  expect(await screen.findByTestId("dictation-start")).toBeInTheDocument();
  expect(remove).toHaveBeenCalled();
});

test("Cancel keeps nothing", async () => {
  const onText = jest.fn();
  render(<DictationButton onText={onText} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await screen.findByTestId("dictation-active");
  const captureId = plugin.start.mock.calls[0][0].captureId;
  fireEvent.click(screen.getByTestId("dictation-cancel"));
  expect(await screen.findByTestId("dictation-message")).toHaveTextContent("nothing was kept");
  expect(plugin.cancel).toHaveBeenLastCalledWith({ captureId });
  expect(onText).not.toHaveBeenCalled();
});

test("leaving the screen stops it and keeps what was heard as a draft", async () => {
  const onText = jest.fn();
  render(<DictationButton onText={onText} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await screen.findByTestId("dictation-active");
  const captureId = plugin.start.mock.calls[0][0].captureId;
  act(() => emit({ type: "interrupted", captureId, text: "Hay for June", reason: "left_screen" }));
  expect(onText).toHaveBeenCalledWith("Hay for June");
  expect(await screen.findByTestId("dictation-message")).toHaveTextContent("nothing has been sent");
});

// FF-48-R003: the card says what actually stopped the capture, and that it never listens in the background.
test.each([
  ["left_screen", "the phone locked or EquineSync left the screen. It never listens in the background."],
  ["audio_interrupted", "a call or another app took the audio"],
  ["audio_route_changed", "the microphone or headphones changed"],
  ["time_limit", "after 5 minutes"],
  ["analyzer_error", "speech recognition stopped working"],
  ["something_new", "Dictation stopped. What it heard"],
  ["constructor", "Dictation stopped. What it heard"],
])("a stop for %s says why", async (reason, words) => {
  render(<DictationButton onText={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await screen.findByTestId("dictation-active");
  const captureId = plugin.start.mock.calls[0][0].captureId;
  act(() => emit({ type: "interrupted", captureId, text: "", reason }));
  const message = await screen.findByTestId("dictation-message");
  expect(message).toHaveTextContent(words);
  expect(message).toHaveTextContent("nothing has been sent");
});

test("a refused microphone says how to turn it on", async () => {
  plugin.start.mockRejectedValue(Object.assign(new Error("denied"), { code: "microphone_denied" }));
  render(<DictationButton onText={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  expect(await screen.findByTestId("dictation-message")).toHaveTextContent("Turn it on in Settings");
  expect(remove).toHaveBeenCalled();
});

test("leaving the page while listening cancels the capture", async () => {
  const view = render(<DictationButton onText={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await screen.findByTestId("dictation-active");
  view.unmount();
  expect(plugin.cancel).toHaveBeenCalled();
});

test("cancel or leaving while the phone is still starting never leaves it listening", async () => {
  let finishStart;
  plugin.start.mockImplementation(() => new Promise((resolve) => { finishStart = resolve; }));
  const view = render(<DictationButton onText={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  expect(await screen.findByTestId("dictation-stop")).toBeDisabled(); // nothing to stop until it listens
  const idCancels = () => plugin.cancel.mock.calls.filter(([args]) => args && args.captureId).length;
  fireEvent.click(screen.getByTestId("dictation-cancel"));
  await waitFor(() => expect(idCancels()).toBe(1));
  await act(async () => { finishStart({ listening: true }); });
  // The late start is cancelled again, by its own id, and its listener removed.
  await waitFor(() => expect(idCancels()).toBe(2));
  expect(remove).toHaveBeenCalled();
  expect(await screen.findByTestId("dictation-start")).toBeInTheDocument();
  view.unmount();

  plugin.cancel.mockClear();
  remove.mockClear();
  const second = render(<DictationButton onText={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await screen.findByTestId("dictation-active");
  second.unmount();
  expect(idCancels()).toBe(1);
  await act(async () => { finishStart({ listening: true }); });
  expect(idCancels()).toBe(2);
  expect(remove).toHaveBeenCalled();
});

test("the page is told while dictation is active", async () => {
  const onActiveChange = jest.fn();
  render(<DictationButton onText={jest.fn()} onActiveChange={onActiveChange} />);
  fireEvent.click(await screen.findByTestId("dictation-start"));
  await waitFor(() => expect(onActiveChange).toHaveBeenLastCalledWith(true));
  fireEvent.click(screen.getByTestId("dictation-stop"));
  await waitFor(() => expect(onActiveChange).toHaveBeenLastCalledWith(false));
});
