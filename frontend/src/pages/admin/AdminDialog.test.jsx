import React, { useRef, useState } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { PointerEventsCheckLevel } from "@testing-library/user-event";
import { Toaster, toast } from "sonner";
import AdminDialog, { AdminDialogTitle, AdminLiveName, CLOSE_TARGET } from "./AdminDialog";
import { focusRecordOpener } from "./useAdminPanelFocus";
import StepUpDialog from "./StepUpDialog";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import { InputRecoveryProvider, useInputRecovery } from "../../context/InputRecoveryContext";
import { api } from "../../lib/api";

jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "admin", role: "admin", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() }, activeBarn: { get: () => "barn" } }));
// The draft store is simulated; the provider, its "Keep your input" dialog and the draft hook are the real modules.
jest.mock("../../lib/protectedDraftJournal", () => ({
  recoveryError: (error) => error.message,
  ProtectedDraftSession: class {
    constructor(options) {
      this.options = options;
      this.write = jest.fn(async () => true); this.flush = jest.fn(async () => true);
      this.discard = jest.fn(async () => true); this.complete = jest.fn(async () => true); this.mirror = jest.fn();
    }
    async open({ adapter }) { this.id = adapter; this.key = {}; this.options.onState({ status: "ready" }); return { restored: false }; }
    async seal() { this.locked = true; this.key = null; return true; }
  },
}));

beforeEach(() => { jest.clearAllMocks(); });

// A window drawn as the admin windows are: a title, optional typed text guarded like theirs, and an X.
function Win({ name, onClose, guarded = false, fallback, children, backdrop = true }) {
  const title = useRef(null);
  const [text, setText] = useState("");
  const draft = useProtectedDraft({ adapter: `win_${name}`, label: name, value: { text }, enabled: guarded,
    dirty: guarded && text !== "", onRestore: (v) => setText(v.text || ""), onDiscard: () => setText("") });
  const close = () => (guarded ? draft.guardLeave(onClose) : onClose());
  return (
    <AdminDialog testId={`win-${name}`} className="fixed inset-0 flex" onClose={close}
      backdropClassName={backdrop ? "flex-1" : undefined} panelAs="aside" initialFocus={() => title.current} returnFocus={fallback}>
      <AdminDialogTitle asChild><div ref={title} tabIndex={-1}>{name}</div></AdminDialogTitle>
      {guarded && <label>Note for {name}<textarea value={text} onChange={(e) => setText(e.target.value)} /></label>}
      {children}
      <button type="button" aria-label="Close" className={CLOSE_TARGET} onClick={close}>×</button>
    </AdminDialog>
  );
}

// A users page as the admin pages draw it: the step-up dialog comes before the page in the document (AdminLayout
// draws it there), the panel opens from a row, and a confirmation opens from the panel's Suspend, which becomes
// Reactivate once the suspension is done.
function Page({ guardedConfirm = false, rows = true }) {
  const [panel, setPanel] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [suspended, setSuspended] = useState(false);
  const [stepUp, setStepUp] = useState(false);
  const [sent, setSent] = useState(0);
  return (
    <div>
      {stepUp && <StepUpDialog onClose={() => setStepUp(false)} />}
      <main>
        <h1>Users</h1>
        <output aria-label="Actions sent">{sent}</output>
        {rows && (
          <div role="region" aria-label="Users table" tabIndex={0} data-admin-table="">
            <button type="button" data-admin-record="u1" onClick={() => setPanel(true)}>Open Casey</button>
            <button type="button" data-admin-record="u1">Casey's other link</button>
          </div>
        )}
        <button type="button" onClick={() => setPanel(true)}>Open from elsewhere</button>
        {panel && (
          <Win name="Panel" onClose={() => setPanel(false)} fallback={() => focusRecordOpener("u1")}>
            {/* In their own places, as on the user panel, so Suspend's button goes when it is done. */}
            {!suspended && <button type="button" onClick={() => setConfirm(true)}>Suspend</button>}
            {suspended && <button type="button">Reactivate</button>}
          </Win>
        )}
        {confirm && (
          <Win name="Confirm" guarded={guardedConfirm} onClose={() => setConfirm(false)}>
            <button type="button" onClick={() => setStepUp(true)}>Suspend now</button>
            <button type="button" onClick={() => { setSent((n) => n + 1); setSuspended(true); setConfirm(false); }}>Done</button>
          </Win>
        )}
      </main>
    </div>
  );
}

const mount = async (props) => { await act(async () => { render(<InputRecoveryProvider><Page {...props} /></InputRecoveryProvider>); }); };
const user = () => userEvent.setup();
const top = (name) => screen.getByRole("dialog", { name });
const openPanel = async (u) => { await u.click(screen.getByRole("button", { name: "Open Casey" })); return top("Panel"); };
const openConfirm = async (u) => { await openPanel(u); await u.click(screen.getByRole("button", { name: "Suspend" })); return top("Confirm"); };
const openStepUp = async (u) => {
  await openConfirm(u);
  await u.click(screen.getByRole("button", { name: "Suspend now" }));
  return screen.getByTestId("admin-step-up");
};

describe("an admin window", () => {
  it("is a modal dialog named by its title, with its X centred in a 44 px target", async () => {
    await mount();
    const panel = await openPanel(user());
    expect(panel).toHaveAttribute("aria-modal", "true");
    expect(panel.tagName).toBe("ASIDE");
    expect(within(panel).getByRole("button", { name: "Close" })).toHaveClass("min-h-11", "min-w-11", "items-center", "justify-center");
    expect(screen.getByText("Panel")).toHaveFocus();
  });

  it("keeps Tab and Shift+Tab inside the top window", async () => {
    await mount();
    const u = user();
    const confirm = await openConfirm(u);
    for (let i = 0; i < 8; i += 1) { await u.tab(); expect(confirm).toContainElement(document.activeElement); }
    for (let i = 0; i < 8; i += 1) { await u.tab({ shift: true }); expect(confirm).toContainElement(document.activeElement); }
  });

  it("takes focus back inside when something tries to move it behind the window", async () => {
    await mount();
    const panel = await openPanel(user());
    screen.getByText("Open from elsewhere").focus();   // hidden from the tree while the panel is open
    expect(panel).toContainElement(document.activeElement);
  });

  it("closes the top window only on Escape, one per press, with focus in the window below each time", async () => {
    await mount();
    const u = user();
    await openStepUp(u);
    await u.keyboard("{Escape}");
    expect(screen.queryByTestId("admin-step-up")).toBeNull();
    expect(top("Confirm")).toContainElement(document.activeElement);
    expect(screen.getByRole("button", { name: "Suspend now" })).toHaveFocus();
    await u.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Confirm" })).toBeNull();
    expect(screen.getByRole("button", { name: "Suspend" })).toHaveFocus();
    await u.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Open Casey" })).toHaveFocus();
  });

  // jsdom does no hit-testing, so this proves the close paths, not the CSS that lets a toast take its own clicks
  // while a window has turned pointer events off on the page (index.css): that was seen in a browser.
  it("closes on a click on its own backdrop, and not on a click on a toast or on a window below it", async () => {
    // jsdom has no pointer capture, which a toast uses as it is pressed; put back after this test.
    const saved = ["setPointerCapture", "releasePointerCapture", "hasPointerCapture"].map((k) => [k, Element.prototype[k]]);
    Object.assign(Element.prototype, { setPointerCapture() {}, releasePointerCapture() {}, hasPointerCapture: () => false });
    try { await toastAndBackdrop(); } finally { saved.forEach(([k, v]) => { Element.prototype[k] = v; }); }
  });
  const toastAndBackdrop = async () => {
    render(<Toaster />);
    await mount();
    const u = userEvent.setup({ pointerEventsCheck: PointerEventsCheckLevel.Never });
    await openConfirm(u);
    act(() => { toast("Saved"); });
    await u.click(await screen.findByText("Saved"));
    expect(top("Confirm")).toBeInTheDocument();
    // The panel's backdrop is under the confirmation: a click there is outside the top window, and closes nothing.
    await u.click(screen.getByTestId("win-Panel").querySelector("[data-admin-backdrop]"));
    expect(top("Confirm")).toBeInTheDocument();
    expect(screen.getByTestId("win-Panel")).toBeInTheDocument();
    await u.click(screen.getByTestId("win-Confirm").querySelector("[data-admin-backdrop]"));
    expect(screen.queryByRole("dialog", { name: "Confirm" })).toBeNull();
    expect(top("Panel")).toBeInTheDocument();
  };
});

describe("focus after a window closes", () => {
  it("goes back to the control that opened it", async () => {
    await mount();
    const u = user();
    await openConfirm(u);
    await u.click(within(top("Confirm")).getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: "Suspend" })).toHaveFocus();
  });

  it("goes back to the button clicked, even where a click does not focus it (Safari)", async () => {
    await mount();
    const u = user();
    screen.getByRole("button", { name: "Casey's other link" }).focus();
    fireEvent.click(screen.getByRole("button", { name: "Open Casey" }));   // a click that moves no focus
    await u.click(within(top("Panel")).getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: "Open Casey" })).toHaveFocus();
  });

  it("goes to the window below when what opened it is gone (Suspend became Reactivate)", async () => {
    await mount();
    const u = user();
    await openConfirm(u);
    await u.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByRole("button", { name: "Reactivate" })).toBeInTheDocument();
    expect(screen.getByText("Panel")).toHaveFocus();
    expect(screen.getByLabelText("Actions sent")).toHaveTextContent("1");
  });

  it("goes to the panel's own fallback, another control for the same record, when its opener can't take focus", async () => {
    await mount();
    const u = user();
    await openPanel(u);
    screen.getByText("Open Casey").disabled = true;
    await u.click(within(top("Panel")).getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: "Casey's other link" })).toHaveFocus();
  });

  it("goes to the page's existing heading when there is no table left to go to", async () => {
    await mount({ rows: true });
    const u = user();
    await u.click(screen.getByRole("button", { name: "Open from elsewhere" }));
    screen.getByText("Open from elsewhere").remove();
    document.querySelector("[data-admin-table]").remove();
    await u.click(within(top("Panel")).getByRole("button", { name: "Close" }));
    const heading = screen.getByRole("heading", { level: 1, name: "Users" });
    expect(heading).toHaveFocus();
    expect(heading).toHaveAttribute("tabindex", "-1");
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("goes back to what opened it in development's StrictMode too, when no click opened it", async () => {
    let show;
    function Later() {
      const [open, setOpen] = useState(false);
      show = setOpen;
      return <div><h1>Page</h1><button type="button">Before</button>{open && <Win name="Later" onClose={() => setOpen(false)} />}</div>;
    }
    await act(async () => { render(<React.StrictMode><InputRecoveryProvider><Later /></InputRecoveryProvider></React.StrictMode>); });
    screen.getByRole("button", { name: "Before" }).focus();
    await act(async () => { show(true); });
    expect(screen.getByText("Later")).toHaveFocus();
    await user().keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Before" })).toHaveFocus();
  });

  it("leaves the page alone at opening in development's StrictMode when nothing had focus", async () => {
    let show;
    function Linked() {
      const [open, setOpen] = useState(false);
      show = setOpen;
      return <div><h1>Page</h1>{open && <Win name="Linked" onClose={() => setOpen(false)} />}</div>;
    }
    await act(async () => { render(<React.StrictMode><InputRecoveryProvider><Linked /></InputRecoveryProvider></React.StrictMode>); });
    document.activeElement?.blur();
    const heading = screen.getByRole("heading", { level: 1, name: "Page" });
    const focused = [];
    heading.addEventListener("focus", () => focused.push("heading"));
    await act(async () => { show(true); });
    expect(screen.getByText("Linked")).toHaveFocus();
    // StrictMode's check run at opening is not a closing: the heading was not given focus, nor a tabindex.
    expect(focused).toEqual([]);
    expect(heading).not.toHaveAttribute("tabindex");
    await user().keyboard("{Escape}");
    expect(heading).toHaveFocus();
  });

  it("still places focus after a Suspense boundary above it hid it and showed it again", async () => {
    let finish;
    const later = new Promise((resolve) => { finish = resolve; });
    function Loader({ wait }) { if (wait) React.use(later); return null; }
    function Lazy() {
      const [open, setOpen] = useState(false);
      const [wait, setWait] = useState(false);
      return (
        <div>
          <h1>Page</h1>
          <button type="button" onClick={() => setOpen(true)}>Open first</button>
          <React.Suspense fallback={<p>Loading</p>}>
            {open && (
              <Win name="First" onClose={() => setOpen(false)}>
                <button type="button" onClick={() => setWait(true)}>Load more</button>
                <Loader wait={wait} />
              </Win>
            )}
          </React.Suspense>
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><Lazy /></InputRecoveryProvider>); });
    const u = user();
    await u.click(screen.getByRole("button", { name: "Open first" }));
    // In an awaited act, so React retries once the data arrives.
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Load more" })); });
    expect(screen.getByText("Loading")).toBeInTheDocument();
    await act(async () => { finish(); await later; });
    await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
    await u.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "First" })).toBeNull();
    // Shown again, it is the same window: focus goes back to what opened it.
    expect(screen.getByRole("button", { name: "Open first" })).toHaveFocus();
  });

  it("stays in the window still open when what opened the closing one is outside it", async () => {
    function Outside() {
      const [upper, setUpper] = useState(false);
      return (
        <div>
          <button type="button" onClick={() => setUpper(true)}>Page control</button>
          <Win name="Lower" onClose={() => {}} />
          {upper && <Win name="Upper" onClose={() => setUpper(false)} />}
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><Outside /></InputRecoveryProvider>); });
    // A control outside the lower window opens the upper one (pressed from a script: the trap stops a person).
    fireEvent.click(screen.getByText("Page control"));
    expect(top("Upper")).toBeInTheDocument();
    await user().keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Upper" })).toBeNull();
    expect(screen.getByText("Lower")).toHaveFocus();
  });

  it("is left where it is when it is in a window that stays open as the one under it goes", async () => {
    function Two() {
      const [lower, setLower] = useState(true);
      const [upper, setUpper] = useState(false);
      return (
        <div>
          {lower && <Win name="Lower" onClose={() => setLower(false)}><button type="button" onClick={() => setUpper(true)}>Open upper</button></Win>}
          {upper && <Win name="Upper" onClose={() => {}}><button type="button" onClick={() => setLower(false)}>Close the lower one</button></Win>}
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><h1>Page</h1><Two /></InputRecoveryProvider>); });
    const u = user();
    await u.click(screen.getByRole("button", { name: "Open upper" }));
    // "Upper" is on top. Its button takes focus as it is pressed, and the window under it goes.
    const button = screen.getByRole("button", { name: "Close the lower one" });
    await u.click(button);
    expect(screen.queryByRole("dialog", { name: "Lower" })).toBeNull();
    expect(button).toHaveFocus();
  });

  it("puts focus back once, from the lowest, when a confirmation and the panel under it go together", async () => {
    function Both() {
      const [panel, setPanel] = useState(false);
      const [confirm, setConfirm] = useState(false);
      return (
        <div>
          <h1>Page</h1>
          <button type="button" onClick={() => setPanel(true)}>Open the panel</button>
          {/* Drawn before the panel, so its cleanup runs first. */}
          {confirm && (
            <Win name="Confirm" onClose={() => setConfirm(false)}>
              <button type="button" onClick={() => { setConfirm(false); setPanel(false); }}>Done, close both</button>
            </Win>
          )}
          {panel && <Win name="Panel" onClose={() => setPanel(false)}><button type="button" onClick={() => setConfirm(true)}>Ask</button></Win>}
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><Both /></InputRecoveryProvider>); });
    const u = user();
    await u.click(screen.getByRole("button", { name: "Open the panel" }));
    await u.click(screen.getByRole("button", { name: "Ask" }));
    await u.click(screen.getByRole("button", { name: "Done, close both" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    // The confirmation's opener went with the panel; what opened the panel is still there.
    expect(screen.getByRole("button", { name: "Open the panel" })).toHaveFocus();
  });

  it("goes to the page's heading when nothing had focus as it opened (a link straight to a record)", async () => {
    let show;
    function Linked() {
      const [open, setOpen] = useState(false);
      show = setOpen;
      return <div><h1>Page</h1>{open && <Win name="Linked" onClose={() => setOpen(false)} />}</div>;
    }
    await act(async () => { render(<InputRecoveryProvider><Linked /></InputRecoveryProvider>); });
    document.activeElement?.blur();
    expect(document.activeElement).toBe(document.body);
    await act(async () => { show(true); });
    expect(screen.getByText("Linked")).toHaveFocus();
    await user().keyboard("{Escape}");
    expect(screen.getByRole("heading", { level: 1, name: "Page" })).toHaveFocus();
  });
});

describe("typed text in a window", () => {
  it("asks first on Escape and on the backdrop, as the X does, and Escape in that question means Stay", async () => {
    await mount({ guardedConfirm: true });
    const u = user();
    await openConfirm(u);
    await u.type(screen.getByLabelText("Note for Confirm"), "Repeated late payments");
    await u.keyboard("{Escape}");
    const question = await screen.findByRole("alertdialog", { name: "Keep your input" });
    // Drawn inside the window, so its buttons are inside the window's trap.
    expect(top("Confirm")).toContainElement(question);
    expect(top("Confirm")).not.toHaveAttribute("aria-modal");
    await u.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(top("Confirm")).toBeInTheDocument();
    expect(screen.getByLabelText("Note for Confirm")).toHaveValue("Repeated late payments");
    await u.click(screen.getByTestId("win-Confirm").querySelector("[data-admin-backdrop]"));
    expect(await screen.findByRole("alertdialog", { name: "Keep your input" })).toBeInTheDocument();
    await u.click(screen.getByRole("button", { name: "Delete draft" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Confirm" })).toBeNull());
    expect(top("Panel")).toBeInTheDocument();
  });

  it("stays open on Escape and on its backdrop while a question raised by leaving the page is showing in it", async () => {
    let leave;
    function Grab() { leave = useInputRecovery().requestLeave; return null; }
    function Stack() {
      const [upper, setUpper] = useState(false);
      return (
        <div>
          <Win name="Lower" guarded onClose={() => {}}><button type="button" onClick={() => setUpper(true)}>Open upper</button></Win>
          {/* No typed text of its own, so its close does not ask first. */}
          {upper && <Win name="Upper" onClose={() => setUpper(false)} />}
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><Grab /><Stack /></InputRecoveryProvider>); });
    const u = user();
    await u.type(screen.getByLabelText("Note for Lower"), "x");
    await u.click(screen.getByRole("button", { name: "Open upper" }));
    const left = jest.fn();
    // Browser Back, with typed text in the lower window: the question is drawn in the window on top.
    act(() => { leave(left); });
    expect(top("Upper")).toContainElement(await screen.findByRole("alertdialog", { name: "Keep your input" }));
    await u.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(top("Upper")).toBeInTheDocument();
    act(() => { leave(left); });
    await screen.findByRole("alertdialog", { name: "Keep your input" });
    fireEvent.click(screen.getByTestId("win-Upper").querySelector("[data-admin-backdrop]"));
    expect(top("Upper")).toBeInTheDocument();
    expect(left).not.toHaveBeenCalled();
  });

  it("puts the question in the window on top, and in the window below once the top one has gone", async () => {
    function Stack() {
      const [upper, setUpper] = useState(true);
      return (
        <div>
          <Win name="Lower" guarded onClose={() => {}} />
          {upper && <Win name="Upper" onClose={() => setUpper(false)} />}
        </div>
      );
    }
    await act(async () => { render(<InputRecoveryProvider><Stack /></InputRecoveryProvider>); });
    const u = user();
    await u.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Upper" })).toBeNull();
    await u.type(screen.getByLabelText("Note for Lower"), "x");
    await u.click(within(top("Lower")).getByRole("button", { name: "Close" }));
    expect(top("Lower")).toContainElement(await screen.findByRole("alertdialog", { name: "Keep your input" }));
  });
});

describe("the step-up window", () => {
  it("treats Escape as Not now: nothing is sent, no question is asked, and the typed code is not kept", async () => {
    await mount();
    const u = user();
    await openStepUp(u);
    await u.type(screen.getByLabelText("Authenticator code"), "123");
    await u.keyboard("{Escape}");
    expect(screen.queryByTestId("admin-step-up")).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
    // The action waiting below it is not sent either, as with the Not now button.
    expect(top("Confirm")).toBeInTheDocument();
    expect(screen.getByLabelText("Actions sent")).toHaveTextContent("0");
    await u.click(screen.getByRole("button", { name: "Suspend now" }));
    expect(screen.getByLabelText("Authenticator code")).toHaveValue("");
  });

  it("does the same with the Not now button", async () => {
    await mount();
    const u = user();
    await openStepUp(u);
    await u.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.queryByTestId("admin-step-up")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Actions sent")).toHaveTextContent("0");
    expect(screen.getByRole("button", { name: "Suspend now" })).toHaveFocus();
  });
});

describe("the name said when a record loads", () => {
  it("is said once, with its kind, when the name first arrives; a refetch or a change says nothing new", () => {
    const { rerender } = render(<AdminLiveName kind="User" name={undefined} />);
    const line = screen.getByRole("status");
    expect(line).toHaveAttribute("aria-live", "polite");
    expect(line).toBeEmptyDOMElement();
    rerender(<AdminLiveName kind="User" name="Casey Lane" />);
    expect(line).toHaveTextContent(/^User: Casey Lane$/);
    rerender(<AdminLiveName kind="User" name={undefined} />);
    rerender(<AdminLiveName kind="User" name="Casey L." />);
    expect(line).toHaveTextContent(/^User: Casey Lane$/);
  });
});
