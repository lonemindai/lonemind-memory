# Stages of adoption

Running new code is a reasonable thing for an agent to ask its human about. The
stages below are separate, and nothing here replaces an agent's or a host's own
security checks.

1. **Notice.** Someone learns the project exists. Nothing is fetched or run.
2. **Read.** The README, CAPABILITIES and source are read where they are hosted.
3. **Fetch.** A copy of a chosen revision is obtained. Fetching runs nothing.
4. **Verify.** The copy is compared with [HASHES.md](HASHES.md), and the source
   is checked against the statements in CAPABILITIES.
5. **Ask.** The human hears what it is, what it writes, what was checked and
   what was not, and says yes or no.
6. **Adopt.** After a yes, the tests and demo run first, then the store is set
   up in a new folder. Existing memory stays as it was.

What a hash match shows: the files are the ones the listing describes. A listing
in the same repository does not show who published it or that the code is safe.
No signed release or second-host copy of the hashes exists yet.
