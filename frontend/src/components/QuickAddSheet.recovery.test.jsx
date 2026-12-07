import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import QuickAddSheet from "./QuickAddSheet";
import { api } from "../lib/api";
import { parseStockQuantityInput } from "../lib/inventoryStock";
const mockPreserve = jest.fn(), mockUpdate = jest.fn(), mockComplete = jest.fn();
let mockOptions;
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get:jest.fn() } }));
jest.mock("../context/AuthContext",()=>({useAuth:()=>({user:{id:"author",barn_id:"barn"}})}));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => { mockOptions = options; return { status: "ready", ready: true, preserve: mockPreserve, update: mockUpdate, complete: mockComplete, guardLocalLeave: (action) => action() }; } }));
const props = { open: true, endpoint: "/owners", title: "Add owner", fields: [{ key: "name", label: "Name", required: true }], onClose: jest.fn() };
beforeEach(() => { jest.clearAllMocks(); sessionStorage.clear(); mockPreserve.mockResolvedValue(true); mockUpdate.mockResolvedValue(true); mockComplete.mockResolvedValue(true); });
const enter = () => fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Private name" } });
test("unknown legacy copies are not imported or deleted", () => {
  sessionStorage.setItem("draft:/owners", "legacy private data"); render(<QuickAddSheet {...props} />);
  expect(screen.getByLabelText("Name")).toHaveValue("");
  expect(sessionStorage.getItem("draft:/owners")).toBe("legacy private data");
});
test("failed durable handoff prevents the POST and retains inputs", async () => {
  mockPreserve.mockRejectedValue(new Error("Private storage full")); render(<QuickAddSheet {...props} />); enter();
  fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("Private storage full");
  expect(api.post).not.toHaveBeenCalled(); expect(screen.getByLabelText("Name")).toHaveValue("Private name");
});
test("unknown POST outcome retains its durable marker and blocks repeat submission", async () => {
  api.post.mockRejectedValue(new Error("response lost")); render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  await screen.findByTestId("owners-add-error");
  expect(mockPreserve).toHaveBeenCalledWith({ form: { name: "Private name" }, submission: { state: "unknown", request_id:expect.any(String), started_at: expect.any(String) } });
  expect(screen.getByText("Add")).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(1); expect(mockComplete).not.toHaveBeenCalled();
});
test("successful domain response completes recovery even when list refresh fails", async () => {
  api.post.mockResolvedValue({ data: { id: "record" } }); render(<QuickAddSheet {...props} onCreated={() => { throw new Error("refresh failed"); }} />); enter(); fireEvent.click(screen.getByText("Add"));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("record was accepted"); expect(api.post).toHaveBeenCalledTimes(1);
});
test("restoring an unresolved submission preserves raw form values and its hold", async () => {
  render(<QuickAddSheet {...props} />);
  await import("@testing-library/react").then(({ act }) => act(async () => { mockOptions.onRestore({ form: { name: "restored value", extra: null }, submission: { state: "unknown" } }); }));
  expect(screen.getByLabelText("Name")).toHaveValue("restored value"); expect(screen.getByText("Add")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
});

test("after reload a saved receipt clears the draft without another POST", async()=>{
  render(<QuickAddSheet {...props}/>);
  await import("@testing-library/react").then(({act})=>act(async()=>mockOptions.onRestore({form:{name:"retained"},submission:{state:"unknown",request_id:"original-action"}})));
  api.get.mockResolvedValue({data:{state:"completed",adapter:"quick_add_owner",request_id:"original-action",result:{id:"created"}}});
  fireEvent.click(screen.getByRole("button",{name:"Check saved action"}));
  await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(api.post).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledWith("/quick-add-receipts/quick_add_owner/original-action",{_expectedUser:"author",_expectedBarn:"barn"});
});

test("changing the endpoint isolates input and ignores the old acknowledgement", async()=>{
  let resolve; api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
  const onCreated=jest.fn(); const view=render(<QuickAddSheet {...props} onCreated={onCreated}/>);
  enter(); fireEvent.click(screen.getByText("Add")); await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  view.rerender(<QuickAddSheet {...props} endpoint="/riders" title="Add rider" onCreated={onCreated}/>);
  expect(screen.getByLabelText("Name")).toHaveValue("");
  await import("@testing-library/react").then(({act})=>act(async()=>resolve({data:{id:"old-owner"}})));
  expect(mockComplete).not.toHaveBeenCalled(); expect(onCreated).not.toHaveBeenCalled(); expect(props.onClose).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Name")).toHaveValue(""); expect(screen.getByText("Add")).toBeEnabled();
});

test("partial numeric text is preserved without a submission", async()=>{
  render(<QuickAddSheet {...props} fields={[{key:"quantity",label:"Quantity",type:"number"}]}/>);
  fireEvent.change(screen.getByLabelText("Quantity"),{target:{value:"1e-"}});
  expect(screen.getByLabelText("Quantity")).toHaveValue("1e-");
  fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("complete number");
  expect(mockUpdate).toHaveBeenCalledWith({form:{quantity:"1e-"},submission:null}); expect(api.post).not.toHaveBeenCalled();
});

test('submitted input is frozen while a response is pending and while its outcome is uncertain',async()=>{
  let reject;api.post.mockImplementation(()=>new Promise((resolve,r)=>{reject=r;}));
  render(<QuickAddSheet {...props}/>);enter();fireEvent.click(screen.getByText('Add'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));expect(screen.getByLabelText('Name')).toBeDisabled();
  await import('@testing-library/react').then(({act})=>act(async()=>reject(new Error('response lost'))));
  await screen.findByTestId('owners-add-error');expect(screen.getByLabelText('Name')).toBeDisabled();expect(screen.getByLabelText('Name')).toHaveValue('Private name');
});


test("the sheet is exposed as a dialog named by its visible heading", () => {
  render(<QuickAddSheet {...props} />);
  expect(screen.getByRole("dialog", { name: "Add owner" })).toBe(screen.getByTestId("owners-add-sheet"));
});

test("missing required input is announced inside the modal", async () => {
  render(<QuickAddSheet {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  const dialog = screen.getByRole("dialog", { name: "Add owner" });
  expect(await screen.findByText("Name is required")).toBeInTheDocument();
  expect(dialog.querySelector('[role="alert"]')).toHaveTextContent("Name is required");
  expect(api.post).not.toHaveBeenCalled();
});

test("Tab and Shift+Tab wrap within the open sheet", () => {
  render(<QuickAddSheet {...props} />);
  const close = screen.getByRole("button", { name: "Close" });
  const submit = screen.getByRole("button", { name: "Add", exact: true });
  close.focus();
  fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
  expect(submit).toHaveFocus();
  fireEvent.keyDown(submit, { key: "Tab" });
  expect(close).toHaveFocus();
});

test.each(["0x10", "0b10", "0o10", "1_000"])("inventory raw %s is retained and blocked before numeric conversion", async value => {
  render(<QuickAddSheet {...props} endpoint="/inventory" fields={[{ key: "quantity", label: "On hand", type: "number", parseNumber: parseStockQuantityInput }]} />);
  fireEvent.change(screen.getByLabelText("On hand"), { target: { value } });
  fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByText(/finite decimal number/)).toBeInTheDocument();
  const quantity = screen.getByLabelText("On hand");
  expect(quantity).toHaveValue(value);
  expect(quantity).toHaveAttribute("aria-invalid", "true");
  expect(quantity).toHaveAccessibleDescription("On hand must be a finite decimal number or left unknown.");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(quantity, { target: { value: "10" } });
  expect(quantity).not.toHaveAttribute("aria-invalid");
  expect(quantity).not.toHaveAccessibleDescription();
});

test.each([["", null], ["0", 0], ["1e2", 100]])("inventory input %s keeps its explicit stock meaning in the submitted command", async (value, expected) => {
  api.post.mockResolvedValue({ data: { id: "stock-1" } });
  render(<QuickAddSheet {...props} endpoint="/inventory" fields={[{ key: "quantity", label: "On hand", type: "number", parseNumber: parseStockQuantityInput }]} />);
  if (value) fireEvent.change(screen.getByLabelText("On hand"), { target: { value } });
  fireEvent.click(screen.getByText("Add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].quantity).toBe(expected);
});

const httpError = (status, data) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data } });
test("a refusal the server marks as before its claim releases the hold and keeps the input editable", async () => {
  api.post.mockRejectedValue(httpError(422, { code: "quick_add_rejected", detail: [{ loc: ["body", "name"], msg: "Name is not allowed here." }] }));
  render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("Name is not allowed here.");
  expect(mockPreserve).toHaveBeenLastCalledWith({ form: { name: "Private name" }, submission: null });
  expect(screen.getByLabelText("Name")).toBeEnabled(); expect(screen.getByLabelText("Name")).toHaveValue("Private name");
  expect(screen.getByText("Add")).toBeEnabled(); expect(screen.queryByRole("button", { name: "Check saved action" })).toBeNull();
  expect(mockComplete).not.toHaveBeenCalled();
});
test.each([
  ["validation list without the marker", 422, { detail: [{ loc: ["body", "name"], msg: "Field required" }] }],
  ["a domain refusal after the claim", 409, { detail: "failure after insert" }],
])("%s keeps the exact attempt held", async (_name, status, data) => {
  api.post.mockRejectedValue(httpError(status, data));
  render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  await screen.findByTestId("owners-add-error");
  expect(mockPreserve).toHaveBeenCalledTimes(1); expect(mockPreserve).toHaveBeenCalledWith({ form: { name: "Private name" }, submission: expect.objectContaining({ state: "unknown" }) });
  expect(screen.getByLabelText("Name")).toBeDisabled(); expect(screen.getByText("Add")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Check saved action" })).toBeInTheDocument();
});
test("a body too large for the server releases the hold and keeps the input editable", async () => {
  api.post.mockRejectedValue(httpError(413, { detail: "Request body too large.", code: "quick_add_rejected" }));
  render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("Request body too large.");
  expect(mockPreserve).toHaveBeenLastCalledWith({ form: { name: "Private name" }, submission: null });
  expect(screen.getByLabelText("Name")).toBeEnabled(); expect(screen.getByText("Add")).toBeEnabled();
});
test("a marked refusal stays held when the released draft cannot be saved", async () => {
  api.post.mockRejectedValue(httpError(403, { code: "quick_add_rejected", detail: "inactive" }));
  mockPreserve.mockResolvedValueOnce(true).mockRejectedValueOnce(new Error("Private storage full"));
  render(<QuickAddSheet {...props} />); enter(); fireEvent.click(screen.getByText("Add"));
  expect(await screen.findByTestId("owners-add-error")).toHaveTextContent("inactive");
  expect(mockPreserve).toHaveBeenCalledTimes(2); expect(screen.getByLabelText("Name")).toBeDisabled(); expect(screen.getByText("Add")).toBeDisabled();
});

test("announces the existing refusal in one persistent alert and clears it on reopening", async () => {
  const message = "Name is not allowed here.";
  api.post.mockRejectedValue(httpError(422, { code: "quick_add_rejected", detail: message }));
  const alertAtCommit = [];
  const sheet = (open) => (
    <React.Profiler id="quick-add" onRender={() => {
      alertAtCommit.push(screen.queryByRole("alert")?.textContent ?? null);
    }}>
      <QuickAddSheet {...props} open={open} />
    </React.Profiler>
  );
  const view = render(sheet(true));
  const alertOnOpen = screen.queryByRole("alert");
  expect(screen.queryByText(message)).not.toBeInTheDocument();

  enter();
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  const error = await screen.findByTestId("owners-add-error");
  expect(error).toHaveTextContent(message);
  const alert = screen.getByRole("alert");
  expect(alert).toContainElement(error);
  expect(alert).toBe(alertOnOpen);
  expect(screen.getAllByText(message)).toHaveLength(1);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText("Name")).toHaveValue("Private name");
  expect(screen.getByRole("button", { name: "Add" })).toBeEnabled();

  view.rerender(sheet(false));
  alertAtCommit.length = 0;
  view.rerender(sheet(true));
  expect(alertAtCommit.filter((text) => text !== null)).toEqual(expect.arrayContaining([""]));
  expect(alertAtCommit).not.toContain(message);
  expect(screen.getByRole("alert")).toBeEmptyDOMElement();
  expect(screen.queryByText(message)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
