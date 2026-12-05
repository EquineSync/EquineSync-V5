# Direct-first reproduction

## Exact source

- PR head: `c6a81cd78aa365e318c3afc0a873494caf60fa84`
- PR base: `8a0b7bf4935c7be2f8d62f703c4bb57283e01828`
- Source tree: `403e8ae3d71fb1400c71b27d2b351a293701d20b`

## Scenario

Using the same synthetic actor, canonical action, resource, payload, and legal
64-hex editor receipt id:

1. Run the direct canonical action first with the receipt id as
   `Idempotency-Key`.
2. Confirm the direct result succeeds and its claim is completed without an
   `association`.
3. Run the alias under the already-admitted receipt binding.
4. Confirm it returns `409 admin_action_unresolved`, makes no additional effect
   or audit write, and cannot convert the direct claim into an alias claim.

## Result

The disposable probe completed successfully because it reproduced the unsafe
ordering.  Its product assertions demonstrate the bypass/stranding condition,
not a desired behavior:

```
1 passed in 3.50s
```

The private runner used only loopback MongoDB, cleared/synthetic environment
values, disabled external lifecycle work, and recorded no blocked external
connections.
