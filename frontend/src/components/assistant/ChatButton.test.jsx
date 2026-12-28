// The chat button (ChatButton.jsx): when it shows, a tap opens the chat, a drag moves it and opens nothing, it can be
// moved without dragging, Stead's face inside it stays decorative, and its side is never stored.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import ChatButton from "./ChatButton";
import { ChatButtonPlacementProvider, useChatButtonPlacement } from "./ChatButtonPlacement";
import { MOVED_TO_LEFT, MOVED_TO_RIGHT, MOVE_TO_LEFT_LABEL, OPEN_CHAT_LABEL } from "./assistantNames";
import { STEAD_REVEAL_KEY } from "../stead/Stead";
import useWriteQueueStatus from "../../hooks/useWriteQueueStatus";

jest.mock("../../hooks/useWriteQueueStatus", () => ({ __esModule: true, default: jest.fn() }));

// jsdom has no PointerEvent; a MouseEvent with a pointer id and type stands in for one.
if (typeof window.PointerEvent !== "function") {
  class TestPointerEvent extends MouseEvent {
    constructor(type, init = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 1;
      this.pointerType = init.pointerType ?? "touch";
    }
  }
  window.PointerEvent = TestPointerEvent;
}

const REST = { left: 299, right: 355, top: 600, bottom: 656, width: 56, height: 56, x: 299, y: 600 };

beforeEach(() => {
  process.env.REACT_APP_ENABLE_STEAD = "true";
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.innerWidth = 375;
  window.matchMedia = jest.fn().mockImplementation((query) => ({ matches: false, media: query }));
  useWriteQueueStatus.mockReturnValue({ unsent: 0, failed: 0, held: 0 });
  jest.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(REST);
});
afterEach(() => {
  delete process.env.REACT_APP_ENABLE_STEAD;
  jest.restoreAllMocks();
});

const shell = (props = {}, children = null) => (
  <ChatButtonPlacementProvider>
    <ChatButton available route="/horses" onOpen={props.onOpen || jest.fn()} {...props} />
    {children}
  </ChatButtonPlacementProvider>
);
const button = () => screen.getByTestId("chat-button");
const press = (target, x, y, extra = {}) => fireEvent.pointerDown(target, { clientX: x, clientY: y, pointerId: 7, button: 0, ...extra });
const move = (target, x, y) => fireEvent.pointerMove(target, { clientX: x, clientY: y, pointerId: 7 });
const lift = (target, x, y) => fireEvent.pointerUp(target, { clientX: x, clientY: y, pointerId: 7 });

test("it shows only when the account may ask, the chat is closed and the screen allows it", () => {
  const { rerender } = render(shell({ available: false }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell({ available: undefined }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell({ available: "yes" }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell({ open: true }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell({ route: "/billing/success" }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell({ route: "/forms-signatures" }));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  rerender(shell());
  expect(button()).toBeInTheDocument();
});

test("it rests at the lower right, with Stead's face and the button's own name", () => {
  render(shell());
  expect(button()).toHaveAttribute("data-side", "right");
  expect(button()).toHaveClass("chat-button", "chat-button--right");
  expect(screen.getByRole("button", { name: OPEN_CHAT_LABEL })).toBe(button());
  // The face is decorative: the button carries the label and the action.
  const face = screen.getByTestId("stead-badge");
  expect(face).toHaveAttribute("aria-hidden", "true");
  expect(face).toHaveAttribute("data-stead-surface", "chat_button");
  expect(face).not.toHaveAttribute("tabindex");
  expect(face.onclick).toBeNull();
  expect(button().querySelector("img")).toHaveAttribute("alt", "");
  expect(button().textContent).toBe("");
});

test.each([
  ["the Stead switch is off", () => { process.env.REACT_APP_ENABLE_STEAD = "false"; }, "/horses"],
  ["the screen is one Stead never appears on", () => {}, "/medications"],
  ["offline writes are waiting", () => useWriteQueueStatus.mockReturnValue({ unsent: 2, failed: 0, held: 0 }), "/horses"],
  ["the write queue cannot be read", () => useWriteQueueStatus.mockReturnValue({ unsent: NaN, failed: NaN, held: NaN }), "/horses"],
])("where the face is refused (%s) the button shows its label in words", (_, setUp, route) => {
  setUp();
  render(shell({ route }));
  expect(screen.queryByTestId("stead-badge")).toBeNull();
  expect(button().textContent).toBe(OPEN_CHAT_LABEL);
  expect(screen.getByRole("button", { name: OPEN_CHAT_LABEL })).toBe(button());
});

test("a tap opens the chat", () => {
  const onOpen = jest.fn();
  render(shell({ onOpen }));
  press(button(), 320, 620);
  move(button(), 324, 625);        // under the drag threshold: still a tap
  lift(button(), 324, 625);
  fireEvent.click(button());
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(button()).toHaveAttribute("data-side", "right");
});

test("the keyboard opens it too", () => {
  const onOpen = jest.fn();
  render(shell({ onOpen }));
  fireEvent.click(button());       // Enter and Space on a button arrive as its click
  expect(onOpen).toHaveBeenCalledTimes(1);
});

test("a drag carries the button, snaps it to the nearer side, and opens nothing", () => {
  const onOpen = jest.fn();
  render(shell({ onOpen }));
  press(button(), 320, 620);
  move(button(), 200, 610);
  expect(button()).toHaveClass("chat-button--dragging");
  expect(button().style.transform).toBe("translate(-120px, -10px)");
  move(button(), 40, 700);         // never below where it rests
  expect(button().style.transform).toBe("translate(-280px, 0px)");
  lift(button(), 40, 700);
  fireEvent.click(button());       // the click a drag ends with
  expect(onOpen).not.toHaveBeenCalled();
  expect(button()).toHaveAttribute("data-side", "left");
  expect(button()).toHaveClass("chat-button--left");
  expect(button().style.transform).toBe("");
  expect(screen.getByTestId("chat-button-moved").textContent).toBe(MOVED_TO_LEFT);
  // The next tap opens it as usual.
  press(button(), 40, 620);
  lift(button(), 40, 620);
  fireEvent.click(button());
  expect(onOpen).toHaveBeenCalledTimes(1);
});

test("a drag released on the same half leaves it where it was", () => {
  render(shell());
  press(button(), 320, 620);
  move(button(), 260, 500);
  lift(button(), 260, 500);
  expect(button()).toHaveAttribute("data-side", "right");
  expect(screen.getByTestId("chat-button-moved").textContent).toBe("");
});

test("a cancelled drag puts it back and moves nothing", () => {
  const onOpen = jest.fn();
  render(shell({ onOpen }));
  press(button(), 320, 620);
  move(button(), 40, 620);
  fireEvent.pointerCancel(button(), { pointerId: 7 });
  expect(button().style.transform).toBe("");
  expect(button()).toHaveAttribute("data-side", "right");
  lift(button(), 40, 620);         // a late lift belongs to no press
  expect(button()).toHaveAttribute("data-side", "right");
});

test("another pointer, and a mouse's other buttons, do not move it", () => {
  render(shell());
  press(button(), 320, 620, { pointerType: "mouse", button: 2 });
  move(button(), 40, 620);
  lift(button(), 40, 620);
  expect(button()).toHaveAttribute("data-side", "right");
  press(button(), 320, 620);
  fireEvent.pointerMove(button(), { clientX: 40, clientY: 620, pointerId: 9 });
  fireEvent.pointerUp(button(), { clientX: 40, clientY: 620, pointerId: 9 });
  expect(button()).toHaveAttribute("data-side", "right");
});

test("the arrow keys move it, and say so", () => {
  const onOpen = jest.fn();
  render(shell({ onOpen }));
  expect(button()).toHaveAttribute("aria-keyshortcuts", "ArrowLeft ArrowRight");
  fireEvent.keyDown(button(), { key: "ArrowLeft" });
  expect(button()).toHaveAttribute("data-side", "left");
  expect(screen.getByTestId("chat-button-moved").textContent).toBe(MOVED_TO_LEFT);
  fireEvent.keyDown(button(), { key: "ArrowRight" });
  expect(button()).toHaveAttribute("data-side", "right");
  expect(screen.getByTestId("chat-button-moved").textContent).toBe(MOVED_TO_RIGHT);
  fireEvent.keyDown(button(), { key: "ArrowUp" });
  expect(button()).toHaveAttribute("data-side", "right");
  expect(onOpen).not.toHaveBeenCalled();
});

function MoveControl() {
  const { side, moveToOtherSide } = useChatButtonPlacement();
  return <button type="button" onClick={moveToOtherSide}>{side === "right" ? MOVE_TO_LEFT_LABEL : "back"}</button>;
}

test("the open chat's control moves it without a drag, and the move is heard with the chat open", () => {
  const { rerender } = render(shell({ open: true }, <MoveControl />));
  expect(screen.queryByTestId("chat-button")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: MOVE_TO_LEFT_LABEL }));
  expect(screen.getByRole("status").textContent).toBe(MOVED_TO_LEFT);
  rerender(shell({ open: false }, <MoveControl />));
  expect(button()).toHaveAttribute("data-side", "left");
});

test("nothing is stored, so the next opening of the app finds it at the lower right", () => {
  const { unmount } = render(shell());
  fireEvent.keyDown(button(), { key: "ArrowLeft" });
  press(button(), 40, 620);
  move(button(), 300, 620);
  lift(button(), 300, 620);
  fireEvent.keyDown(button(), { key: "ArrowLeft" });
  expect(window.localStorage.length).toBe(0);
  const kept = Array.from({ length: window.sessionStorage.length }, (_, i) => window.sessionStorage.key(i));
  expect(kept.filter((key) => key !== STEAD_REVEAL_KEY)).toEqual([]);   // only the face's own once-a-session reveal
  unmount();
  render(shell());
  expect(button()).toHaveAttribute("data-side", "right");
});

test("a press on it never reaches the shell's edge swipe", () => {
  const swipe = jest.fn();
  document.addEventListener("touchstart", swipe);
  try {
    render(shell());
    fireEvent.touchStart(button(), { touches: [{ clientX: 10, clientY: 620 }] });
    expect(swipe).not.toHaveBeenCalled();
    fireEvent.touchStart(document.body, { touches: [{ clientX: 10, clientY: 620 }] });
    expect(swipe).toHaveBeenCalledTimes(1);
  } finally {
    document.removeEventListener("touchstart", swipe);
  }
});

test("outside the shell's provider it still opens the chat, and stays at the lower right", () => {
  const onOpen = jest.fn();
  render(<ChatButton available route="/horses" onOpen={onOpen} />);
  fireEvent.keyDown(button(), { key: "ArrowLeft" });
  expect(button()).toHaveAttribute("data-side", "right");
  fireEvent.click(button());
  expect(onOpen).toHaveBeenCalledTimes(1);
});
