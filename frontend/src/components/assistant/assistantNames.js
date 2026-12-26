// The in-app AI assistant's names and button words, in one place. Every one is a proposal until it is approved, and
// changing one here changes it everywhere. Titles and buttons are in Title Case: a capital on each word, and the small
// words (a, an, the, and, but, or, nor, for, so, yet, as, at, by, in, of, on, per, to) lowercase unless first or
// last (assistantNames.test.js checks each one).

export const ASSISTANT_NAME = "Stead";

// The chat button's accessible name, and its words when the face is not shown (lib/steadPolicy.js refuses it).
export const OPEN_CHAT_LABEL = "Ask Stead";

// The chat's own title, on the page and at the top of the side panel.
export const CHAT_TITLE = "Ask Stead";

export const REPORT_ANSWER_LABEL = "Report This Answer";

// Moving the button without dragging it (WCAG 2.2, 2.5.7), from the open chat.
export const MOVE_TO_LEFT_LABEL = "Move to Left Side";
export const MOVE_TO_RIGHT_LABEL = "Move to Right Side";

// The chat's other buttons.
export const ASK_LABEL = "Ask";
export const SEND_REPORT_LABEL = "Send Report";
export const CANCEL_LABEL = "Cancel";
export const CLOSE_CHAT_LABEL = "Close Chat";
// A person in their own workspace with no plan (the server's unpaid_workspace): the plan page.
export const CHOOSE_PLAN_LABEL = "Choose a Plan";
// Asking, once per account, whether questions may go to the AI provider, and taking that back.
export const PERMISSION_TITLE = "Before You Ask";
export const ALLOW_LABEL = "Allow and Continue";
export const NOT_NOW_LABEL = "Not Now";
export const PRIVACY_POLICY_LABEL = "Privacy Policy";
export const WITHDRAW_LABEL = "Withdraw Permission";
// The side panel's chat could not be drawn (AssistantPanel.jsx).
export const TRY_AGAIN_LABEL = "Try Again";
export const CHAT_PROBLEM = "The chat could not be shown. Try again to start a new one.";

// What a screen reader hears after the button moves, from either control or a drag.
export const MOVED_TO_LEFT = "The chat button is now on the left side.";
export const MOVED_TO_RIGHT = "The chat button is now on the right side.";

// Each title and button label above, for the Title Case check. Sentences are not titles.
export const TITLES = Object.freeze([
  OPEN_CHAT_LABEL, CHAT_TITLE, REPORT_ANSWER_LABEL, MOVE_TO_LEFT_LABEL, MOVE_TO_RIGHT_LABEL,
  ASK_LABEL, SEND_REPORT_LABEL, CANCEL_LABEL, CLOSE_CHAT_LABEL, CHOOSE_PLAN_LABEL,
  PERMISSION_TITLE, ALLOW_LABEL, NOT_NOW_LABEL, PRIVACY_POLICY_LABEL, WITHDRAW_LABEL, TRY_AGAIN_LABEL,
]);
