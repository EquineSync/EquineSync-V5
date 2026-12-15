import React, { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Eye, EyeOff } from "lucide-react";

/** A password box with a button that shows or hides what was typed. `name` is what the button calls the box. */
export const PasswordInput = forwardRef(function PasswordInput(
  { name = "password", className = "", toggleClassName = "text-equine-inkMuted hover:text-equine-ink", ...props }, ref,
) {
  const [shown, setShown] = useState(false);
  const input = useRef(null);
  useImperativeHandle(ref, () => input.current);

  // A browser can remember what a plain text box held when its form is sent, so the box is hidden again first.
  useEffect(() => {
    const form = input.current?.form;
    if (!form) return undefined;
    const hide = () => setShown(false);
    form.addEventListener("submit", hide);
    return () => form.removeEventListener("submit", hide);
  }, []);

  const Icon = shown ? EyeOff : Eye;
  return (
    <div className="relative">
      {/* Shown, this is a text box: without these two a browser may capitalise it or send it to a spelling service. */}
      <input {...props} ref={input} type={shown ? "text" : "password"} autoCapitalize="none" spellCheck={false}
        className={`es-password-input ${className} pr-12`} />
      <button type="button" onClick={() => setShown((v) => !v)} aria-label={`${shown ? "Hide" : "Show"} ${name}`}
        data-testid={props["data-testid"] ? `${props["data-testid"]}-toggle` : undefined}
        className={`absolute inset-y-0 right-0 w-12 flex items-center justify-center rounded-r-xl transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 ${toggleClassName}`}>
        <Icon className="w-[18px] h-[18px]" aria-hidden="true" />
      </button>
    </div>
  );
});

export default PasswordInput;
