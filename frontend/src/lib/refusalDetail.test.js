// lib/refusalDetail.readRefusal: what a refused request said, for a screen to show. A request that asks for a file is
// handed its refusal's body as a Blob (with the status beside it); any other request is handed the parsed body. The
// answer is always { sentence, code, message }, each a non-empty string or null, and the text of a body that is not
// the app's JSON is never in it.
import { readRefusal } from "./refusalDetail";

const NOTHING = { sentence: null, code: null, message: null };
const refused = (status, data) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data } });
const json = (body) => new Blob([JSON.stringify(body)], { type: "application/json" });
const BAD_GATEWAY = "<html><body><h1>502 Bad Gateway</h1></body></html>";

afterEach(() => { jest.restoreAllMocks(); });

describe("a body that arrives as a Blob (the request asked for a file)", () => {
  test("a route's sentence is returned as the sentence", async () => {
    expect(await readRefusal(refused(404, json({ detail: "Document not found" }))))
      .toEqual({ sentence: "Document not found", code: null, message: null });
  });

  test("a coded refusal is returned as its code and its message", async () => {
    expect(await readRefusal(refused(404, json({ detail: { code: "file_unavailable", message: "File unavailable." } }))))
      .toEqual({ sentence: null, code: "file_unavailable", message: "File unavailable." });
  });

  test("a coded refusal's other keys are left behind", async () => {
    const detail = { code: "premium_required", capability: "document_uploads", state: "locked", plan_code: "service_provider_free",
      message: "This is a Service Provider Premium capability." };
    expect(await readRefusal(refused(403, json({ detail }))))
      .toEqual({ sentence: null, code: "premium_required", message: "This is a Service Provider Premium capability." });
  });

  test.each([
    ["a code with no message", { code: "file_unavailable" }, { sentence: null, code: "file_unavailable", message: null }],
    ["a message with no code", { message: "File unavailable." }, { sentence: null, code: null, message: "File unavailable." }],
    ["a code that is not a string, beside a message", { code: 42, message: "File unavailable." }, { sentence: null, code: null, message: "File unavailable." }],
    ["a message that is not a string, beside a code", { code: "file_unavailable", message: ["File unavailable."] }, { sentence: null, code: "file_unavailable", message: null }],
  ])("%s gives what is usable of it", async (_, detail, read) => {
    expect(await readRefusal(refused(409, json({ detail })))).toEqual(read);
  });

  test.each([
    ["a gateway's page", 502, new Blob([BAD_GATEWAY], { type: "text/html" }), "Bad Gateway"],
    ["a server error's plain text", 500, new Blob(["Internal Server Error"], { type: "text/plain" }), "Internal Server Error"],
    ["JSON that was cut short", 500, new Blob(['{"detail": "Document not f'], { type: "application/json" }), "Document not f"],
  ])("%s, which is not JSON, gives nothing, and none of its text", async (_, status, body, fragment) => {
    const read = await readRefusal(refused(status, body));
    expect(read).toEqual(NOTHING);
    expect(JSON.stringify(read)).not.toContain(fragment);
  });

  test("an empty body gives nothing", async () => {
    expect(await readRefusal(refused(500, new Blob([], { type: "application/json" })))).toEqual(NOTHING);
  });

  test.each([
    ["no detail", { error: "Document not found" }],
    ["a 422's list of fields", { detail: [{ type: "missing", loc: ["query", "download"], msg: "Field required" }] }],
    ["a number", { detail: 404 }],
    ["null", { detail: null }],
    ["an empty sentence", { detail: "" }],
    ["a blank sentence", { detail: "   " }],
    ["an empty object", { detail: {} }],
    ["an object with neither a code nor a message", { detail: { reason: "Document not found" } }],
    ["a blank code and a blank message", { detail: { code: " ", message: "" } }],
    ["a bare string", "Document not found"],
    ["a bare null", null],
    ["a list", [{ detail: "Document not found" }]],
  ])("JSON of a shape it does not know (%s) gives nothing", async (_, body) => {
    expect(await readRefusal(refused(422, json(body)))).toEqual(NOTHING);
  });
});

describe("a plain body (the request did not ask for a file, so the client parsed it)", () => {
  test("a route's sentence is returned as the sentence", async () => {
    expect(await readRefusal(refused(404, { detail: "Horse not found" })))
      .toEqual({ sentence: "Horse not found", code: null, message: null });
  });

  test("a coded refusal is returned as its code and its message", async () => {
    expect(await readRefusal(refused(503, { detail: { code: "recovery_key_unavailable", message: "This protected draft cannot currently be unlocked." } })))
      .toEqual({ sentence: null, code: "recovery_key_unavailable", message: "This protected draft cannot currently be unlocked." });
  });

  // The client parses JSON itself, so a body still a string is whatever stood in front of the app.
  test.each([
    ["a gateway's page", BAD_GATEWAY],
    ["a server error's plain text", "Internal Server Error"],
    ["text that happens to be JSON", '{"detail": "Document not found"}'],
  ])("%s, left as a string, gives nothing", async (_, body) => {
    expect(await readRefusal(refused(502, body))).toEqual(NOTHING);
  });

  test.each([
    ["a 422's list of fields", { detail: [{ type: "missing", loc: ["query", "download"], msg: "Field required" }] }],
    ["no detail", { error: "Document not found" }],
    ["a list", [{ detail: "Document not found" }]],
  ])("a shape it does not know (%s) gives nothing", async (_, body) => {
    expect(await readRefusal(refused(422, body))).toEqual(NOTHING);
  });
});

describe("nothing to read", () => {
  test.each([
    ["no answer at all", new Error("Network Error")],
    ["an answer with no body", refused(500, undefined)],
    ["an answer with an empty body", refused(500, "")],
    ["no error", undefined],
    ["a null error", null],
  ])("%s gives nothing", async (_, err) => {
    expect(await readRefusal(err)).toEqual(NOTHING);
  });
});

// The test DOM's Blob has no text(), as older engines' has not; a browser's has.
describe("how a Blob is read", () => {
  test("with Blob.text() where the Blob has it, and no FileReader", async () => {
    const body = json({ detail: "Document not found" });
    body.text = jest.fn(() => Promise.resolve(JSON.stringify({ detail: "Document not found" })));
    const reading = jest.spyOn(FileReader.prototype, "readAsText");
    expect(await readRefusal(refused(404, body))).toEqual({ sentence: "Document not found", code: null, message: null });
    expect(body.text).toHaveBeenCalledTimes(1);
    expect(reading).not.toHaveBeenCalled();
  });

  test("with a FileReader where it has not", async () => {
    const body = json({ detail: "Document not found" });
    expect(body.text).toBeUndefined();
    const reading = jest.spyOn(FileReader.prototype, "readAsText");
    expect(await readRefusal(refused(404, body))).toEqual({ sentence: "Document not found", code: null, message: null });
    expect(reading).toHaveBeenCalledTimes(1);
    expect(reading).toHaveBeenCalledWith(body);
  });

  test("a Blob.text() that fails gives nothing", async () => {
    const body = json({ detail: "Document not found" });
    body.text = jest.fn(() => Promise.reject(new Error("The file could not be read")));
    expect(await readRefusal(refused(404, body))).toEqual(NOTHING);
  });

  test("a Blob.text() that throws gives nothing", async () => {
    const body = json({ detail: "Document not found" });
    body.text = jest.fn(() => { throw new Error("The file could not be read"); });
    expect(await readRefusal(refused(404, body))).toEqual(NOTHING);
  });

  test("a FileReader that fails gives nothing", async () => {
    jest.spyOn(FileReader.prototype, "readAsText").mockImplementation(function fails() {
      setTimeout(() => this.dispatchEvent(new Event("error")), 0);
    });
    expect(await readRefusal(refused(404, json({ detail: "Document not found" })))).toEqual(NOTHING);
  });
});
