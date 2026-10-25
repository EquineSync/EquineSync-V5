PR #401 at 5d7958ac10b9c09dbd5982395c4084d53a60d35a: REWORK.
Read the review first; send the companion prompt and this pack to Claude Code.
Keep auto-merge off and do not run the staging script with --apply yet.

The three probe programs are offline diagnostic reproductions with injected
Mongo/HTTP/Render fakes. They import the reviewed source from its absolute
local path; reproduce only with that exact source revision and the stated
Python dependencies.
Inspect each program before rerunning. It writes JSON using its original
filename beside itself; use a scratch extraction to preserve packaged output.
The included JSON files record the original executions. No probe is a live
staging execution instruction. The main 54-test suite used local MongoDB only.
The CLI dry run used placeholders, without apply or check-binding.

Evidence JSON preserves the reviewed identity, hashes, commands and limits.
SHA256SUMS.txt covers all other files. ZIP integrity and member hashes checked.
