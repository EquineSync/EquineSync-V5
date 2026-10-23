# Current-main delta, inspected during final-head review

Reviewed PR head: `22c4f36e63e34788466f0fa8911b20c453465abf`.
Integrated base: `d741fb2f426d7dd157d74bf8c5ce8d7c2b359a02`.
Current main: `ba9ddef59dcf69f981ec6bfff9bf308af9571e70` (#486).

Main adds dormant care command plan/receipt handling in `backend/core/editor_commands.py` and its isolated tests in `backend/tests/test_care_instruction_chain_routes.py`. The engine adds an optional `protected_receipt_handler=None` argument and branches guarded by its non-None value. The admin registration/adapter files, audit and step-up inventories, and all admin-portal records are unchanged; the existing admin registration sites do not pass this opt-in. No file overlaps this PR's authored changes.

This is a bounded static integration check, not a new review of #486 or an executed future integration. A bare merge of the exact PR head with this main succeeds in `git merge-tree` with tree `21662af8c857bed09eae4adf766be745d31c95a0`. The actual integration head still needs identity and CI checks; later main changes invalidate this specific preview. No branch was merged or edited by the reviewer.
