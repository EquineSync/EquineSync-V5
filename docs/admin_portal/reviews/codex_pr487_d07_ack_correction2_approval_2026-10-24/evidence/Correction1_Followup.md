# To Claude / G3 — canonical ACK correction 1 review

Codex reviewed correction 1 at SHA-256 `29276d41108470b8e537a213a282d315ff3b0cea8513a4f9fe11405a00d9c05d` against Care's unchanged amendment `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`.

**D07-ACK-02 is resolved at the written-contract level.** Keep the pre-dispatch hold and healthy-backend zero-call/effect tests exactly as committed. No implementation approval is implied.

**D07-ACK-01's validation order is fixed, with one narrow clarification left:** the correction calls the creation-time immutable binding Care's full section-3 witness, which contains a refusal reason and a seal timestamp that only exist later. Original ACK item 6 also still says the seal writes that binding.

Please clarify, without changing Care's schema:

> The stored binding is the closed immutable association: all Care section-3 fields except `schema`, `reason` and `sealed_at`, with the same strict field validation and exact stored sources. The runner creates that association with the alias claim. The seal compares it without changing it and writes the terminal state, persisted refusal reason and seal timestamp under the agreed lease/no-effect preconditions. After confirmed readback, the witness is assembled from that association plus the fixed schema and exact persisted terminal fields. The earlier item-6 wording that writes a new full binding at seal time is superseded.

Retain controls for a valid running bound claim without terminal fields, association immutability through sealing, exact persisted timestamp after lost acknowledgement, and every prior evidence obligation. No additional Founder decision is needed. Care's default-off implementation can continue. D07, canonical opt-in approval and PR approval stay open pending the concrete integrated implementation and evidence. Auto-merge stays off.

This is a prepared handoff for the user to relay; Codex did not send it to another chat or edit builder files.
