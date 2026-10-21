// Test storage adapter for the production createDraftJournal code. Only its
// used IndexedDB surface is implemented: asynchronous requests, serialized
// transactions, commit/abort and read-your-writes. No journal method is mocked.
export function recoveryIndexedDb() {
  const records = new Map();
  const faults = { abortOn: null };
  let transactions = Promise.resolve();
  const copy = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const database = {
    createObjectStore: () => {}, close: () => {},
    transaction: (_store, mode) => {
      let release, aborted = false, settled = false, pending = 0, working;
      const ready = transactions;
      transactions = new Promise(resolve => { release = resolve; });
      const tx = { abort: () => { aborted = true; finish(); } };
      let steps = ready.then(() => { working = new Map([...records].map(([key,value]) => [key,copy(value)])); });
      function finish() {
        if (settled) return;
        settled = true;
        if (!aborted && mode === 'readwrite') { records.clear(); for (const [key,value] of working) records.set(key,copy(value)); }
        if (aborted) tx.onabort?.(); else tx.oncomplete?.();
        release();
      }
      function request(operation) {
        const result = {}; pending += 1;
        steps = steps.then(() => {
          if (aborted) return;
          result.result = copy(operation()); result.onsuccess?.();
        }).catch(error => { result.error = error; aborted = true; result.onerror?.(); }).finally(() => {
          pending -= 1; setTimeout(() => { if (!pending) finish(); }, 0);
        });
        return result;
      }
      tx.objectStore = () => ({
        getAll: () => request(() => [...working.values()]),
        get: key => request(() => working.get(key)),
        put: value => request(() => { if (faults.abortOn?.(value)) throw new Error('Injected transaction abort'); if (mode !== 'readwrite') throw new Error('Readonly'); working.set(value.id,copy(value)); return value.id; }),
        delete: key => request(() => { if (mode !== 'readwrite') throw new Error('Readonly'); return working.delete(key); }),
        openCursor: () => {
          const result = {}; let keys, position = 0;
          const advance = () => {
            pending += 1;
            steps = steps.then(() => {
              if (aborted) return;
              keys ??= [...working.keys()].sort();
              const key = keys[position++];
              result.result = key === undefined ? null : {
                key, value: copy(working.get(key)),
                delete: () => request(() => { if (mode !== 'readwrite') throw new Error('Readonly'); return working.delete(key); }),
                continue: advance,
              };
              result.onsuccess?.();
            }).catch(error => { result.error = error; aborted = true; result.onerror?.(); }).finally(() => {
              pending -= 1; setTimeout(() => { if (!pending) finish(); }, 0);
            });
          };
          advance(); return result;
        },
      });
      return tx;
    },
  };
  let first = true;
  return { records, faults, open: () => {
    const request = {};
    setTimeout(() => { request.result = database; if (first) { first = false; request.onupgradeneeded?.(); } request.onsuccess?.(); }, 0);
    return request;
  } };
}
