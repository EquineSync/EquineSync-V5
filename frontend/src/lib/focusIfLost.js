// Give the keyboard a place when the control just used went away or was disabled. Someone who has moved on to another
// part of the page meanwhile stays where they are.
export default function focusIfLost(target) {
  const active = document.activeElement;
  if (!active || active === document.body) target?.focus();
}
