// Where the in-app AI assistant sits in the app's shell: the chat button, and on a desktop the side panel it opens.
// On a phone the button opens the chat's own page instead (ASSISTANT_PATH), full screen.
//
// The button shows when the server says the account may use the assistant (a 200 from the availability read, even on
// a day whose questions are used up: the chat then says when they come back). The panel closes, and its conversation
// with it, on a screen that never shows the button (hiddenRoutes.js), when the window narrows to a phone's width, and
// when the assistant stops being available; it does not open again by itself.
import React, { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import AssistantPanel from "./AssistantPanel";
import ChatButton from "./ChatButton";
import { useAssistantAvailability } from "./AssistantAvailability";
import { ASSISTANT_PATH, hidesChatButton } from "./hiddenRoutes";

export default function AssistantDock({ desktop }) {
  const { status } = useAssistantAvailability();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const button = useRef(null);
  const returnFocus = useRef(false);
  const available = status === "ready";
  const showPanel = open && Boolean(desktop) && available && !hidesChatButton(pathname);

  useEffect(() => { if (open && !showPanel) setOpen(false); }, [open, showPanel]);
  // Closing the panel hands focus back to the button that opened it.
  useEffect(() => {
    if (open || !returnFocus.current) return;
    returnFocus.current = false;
    button.current?.focus();
  }, [open]);

  // Not every press of a button focuses it. The button takes the focus itself, so that it goes with the button as the
  // chat opens and the chat can take it (AssistantChat.jsx), wherever on the page it was before.
  const onOpen = () => {
    button.current?.focus();
    if (desktop) setOpen(true); else navigate(ASSISTANT_PATH);
  };
  const close = () => { returnFocus.current = true; setOpen(false); };
  return (
    <>
      {/* Mounted only when it can show: the button reads the write queue and the connection, which a screen without
          the assistant has no reason to. */}
      {available && <ChatButton available open={showPanel} onOpen={onOpen} route={pathname} buttonRef={button} />}
      {showPanel && <AssistantPanel onClose={close} />}
    </>
  );
}
