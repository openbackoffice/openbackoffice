/** Opens a phone's keyboard now, for a field that is not on the screen yet.
 *
 *  iOS opens the keyboard only for a `focus()` that happens inside the tap. The
 *  field a tap is about to create (the reply under a mail, a search box) comes a
 *  render later, and focusing it then puts the caret into it with no keyboard, so
 *  the tap has to be repeated. Once the keyboard is open, though, it stays open
 *  when the focus moves from one field to the next. So the tap focuses this
 *  invisible one, and the real field takes over as soon as it exists.
 *
 *  Call it in the click handler, before the state update. */
export function holdKeyboard() {
  if (!window.matchMedia("(pointer: coarse)").matches) return;
  const field = document.createElement("input");
  field.setAttribute("aria-hidden", "true");
  field.tabIndex = -1;
  // 16px, or Safari zooms in on it. Inside the screen, or it scrolls to it.
  field.style.cssText =
    "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;border:0;padding:0;font-size:16px;pointer-events:none";
  document.body.append(field);
  field.addEventListener("blur", () => field.remove(), { once: true });
  field.focus({ preventScroll: true });
  // Nobody took over: do not leave a keyboard standing over nothing.
  window.setTimeout(() => field.isConnected && field.blur(), 1500);
}
