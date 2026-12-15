// Mirrors the durable failure/retry contract in backend/tests/test_arena_holds.py.
// This frontend fixture mocks transport. The backend fixture proves persistence.
// `notice` is the receipt the decision leaves: "failed" (the retry case), "off" (arena notices off), or "unreadable"
// (every read of the receipt fails).
export function installArenaNoticeRetry(api, adapter, row, { notice = "failed" } = {}) {
  const getBase = api.get.getMockImplementation();
  const postBase = api.post.getMockImplementation();
  const command = `/editor-commands/${adapter}/approve`;
  let operation;
  let delivery;
  const receiptPath = () => `/arena-decision-notices/${adapter}/approve/${operation}`;

  api.get.mockImplementation((url, ...args) => {
    if (url === `/editor-sources/${adapter}`) {
      return Promise.resolve({ data: { source_version: "arena-source" } });
    }
    if (url === "/service-requests") {
      return Promise.resolve({ data: operation ? [{ ...row, status: "approved" }] : [row] });
    }
    if (operation && url === receiptPath()) {
      if (delivery === "unreadable") return Promise.reject(new Error("Synthetic receipt read failure"));
      return Promise.resolve({
        data: { id: row.id, status: "approved", notice_status: delivery, retry_available: delivery === "failed" },
      });
    }
    return getBase(url, ...args);
  });

  api.post.mockImplementation((url, body, ...args) => {
    if (url === command) {
      if (operation || body?.data?.target_id !== row.id) throw new Error("Unexpected decision submission");
      operation = body.request_id;
      delivery = notice;
      return Promise.resolve({ data: {
        request_id: operation, adapter, action: "approve", state: "completed",
        result: { id: row.id, status: "approved", notice_operation_id: operation },
      } });
    }
    if (operation && url === receiptPath() + "/retry") {
      if (delivery !== "failed") throw new Error("Unexpected second retry");
      delivery = "delivered";
      return Promise.reject(new Error("Synthetic retry response lost"));
    }
    return postBase(url, body, ...args);
  });

  return { command, receiptPath };
}
