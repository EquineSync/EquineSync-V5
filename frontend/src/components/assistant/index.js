// What the app's shell and routes use of the in-app AI assistant, under plain names: the shell (AppShell.jsx), the
// routes (App.js) and the menus (lib/roleNavigation.js) never name the assistant's character, which lives here and in
// its page only. Its names and words are in assistantNames.js.
import React from "react";
import { AssistantAvailabilityProvider } from "./AssistantAvailability";
import { ChatButtonPlacementProvider } from "./ChatButtonPlacement";

export { default as AssistantDock } from "./AssistantDock";
export { default as AssistantPage } from "../../pages/AskStead";
export { ASSISTANT_PATH } from "./hiddenRoutes";

// Everything the assistant keeps while the app is open, all of it in memory: whether the account may ask, and which
// side the chat button rests on.
export function AssistantProvider({ children }) {
  return (
    <AssistantAvailabilityProvider>
      <ChatButtonPlacementProvider>{children}</ChatButtonPlacementProvider>
    </AssistantAvailabilityProvider>
  );
}
