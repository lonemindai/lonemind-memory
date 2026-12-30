# Keel / Net client contract v1 (test-stage)

1. Address = store identity + shared test scope + kind (fact or document)
   + exact key/name. Local Keel keys encode the address without delimiter
   ambiguity. Each accepted version carries an operation UUID, author,
   observation day, source, server time and original text after filtering.
   Local integer IDs never cross the socket. Creation expects no previous
   UUID. A replacement names exactly the UUID read. Refusal returns the
   current version, never an implicit second save.
2. Keel owns the client's versioned evidence, including queued envelopes.
   Net transports it and serializes competing writes using the existing
   server schema. Project accepted heads through Keel.get: a Net last-valid
   day maps to the following exclusive date (maximum date stays maximum).
   A withdrawn or expired tip never revives an older row. No store conversion.
3. Trusted local user only. Seat comes from the launcher for MCP, not tool
   arguments. Require configured seats and test/ addresses. No admin tools.
   Read only explicitly requested records, never mirror unrelated data.
4. Commit a scrubbed request before sending. Retry the same operation on
   timeout or lost reply, holding while off. Keep confirmed envelopes up to
   30 days for restore replay with original times, before ordinary retries.
   Do not replay an unapproved file. Never retry a stale replacement as a
   new write. Reconcile conflicts at the source.
5. An erase ledger change invalidates the entire disposable client store,
   including queues and sent records, before lookup or resend. An epoch
   change invalidates cached heads. Do not reimport a deleted document:
   require renewed approval after erase. No offline reads if off or unable
   to check local safety data. Erasure cannot recall output already seen.
6. The bridge admits explicit regular test filenames only. Use the last
   confirmed version, require explicit acceptance of owner corrections,
   and record disappearance once as an empty body. Never follow a rename.
