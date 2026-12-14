# Agent runtime safeguards

The HTTP client belongs to one conversation worker/event loop and is closed on success,
failure, compaction and cancellation. Main chat and compaction share that owned client.
Provider transport retries are disabled so they cannot bypass request accounting.

Closing the SSE iterator signals cancellation, including during a silent model request.
One-second stream heartbeats discover disconnected consumers, and socket writes have a
timeout. The event buffer is bounded. Tools check cancellation before starting business
writes and between plan preparation and execution. A transaction already underway may
finish; disconnecting does not undo committed business data.

## Daily allowance

Account settings distinguish `daily_token_warn` (notification only) from
`daily_token_limit` (request admission cutoff). The default hard limit is 200,000 tokens
per account across all projects and conversations. Zero explicitly disables the limit.
Both chat and compaction count. Each request reloads the current account limit.

Before each upstream request, a SQLite `BEGIN IMMEDIATE` transaction checks today's
charges plus pending reservations and reserves input allowance and maximum completion.
The completion cap is at most 4,096 tokens and is reduced to fit the remaining allowance.
The input allowance includes serialized messages, instructions and tool schemas,
estimated conservatively from UTF-8 bytes with additional overhead. Requests that cannot
fit are blocked instead of silently switching models. This avoids concurrent admission
using the same remaining balance, including across service processes.

Reported usage replaces a reservation after a completed response. Failed, cancelled or
missing-usage responses retain at least the reservation and are marked
`estimated_interrupted` or `estimated_ok`. A crash can leave `reserved` rows, which also
remain charged for that day. This intentionally prevents repeated failed calls from
appearing free. Usage totals include these estimates; they are not exact invoices.
Administrators can review status in the usage API and adjust an account's limit.

Requests are charged to their admission day, using Asia/Shanghai midnight. A request
spanning midnight keeps its original date; subsequent requests use the new day's
allowance. Historical logs remain intact. No scheduled reset or cleanup is required.

The cutoff protects application request admission. A gateway's private tokenizer,
unreported reasoning or billing behavior cannot be guaranteed by a local estimate;
configure provider-side spending limits when an exact monetary ceiling is required.
The usage dashboard now counts individual upstream requests, including failed attempts,
rather than only completed conversations.

## Failure boundaries and dependencies

Public errors contain fixed timeout, rate limit, authentication or unavailable messages.
Raw exception details are logged only on the server. Missing optional PydanticAI
dependencies leave business modules importable; AI requests return an explicit unavailable
error instead of entering a background retry queue.

The CSS cleanup in this change only consolidates room-pool search defaults and excludes
that specialized control from generic important form overrides. Other legacy overrides
are retained pending a separate full visual regression pass.
