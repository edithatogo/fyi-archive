# NZ private source evidence

The NZ source-index workflow preserves its GitHub Actions artifact in the private
`edithatogo/fyi-archive-nz-private-evidence` Hugging Face dataset. It verifies the
GitHub artifact's size and SHA-256 before upload, checks that the destination is
private, and downloads the uploaded object again on the runner to verify the same
size and SHA-256. The source and readback files are temporary runner files; the
GitHub artifact also remains subject to its existing retention period. A failed
preservation job fails the workflow rather than reporting durable storage.

To copy an existing unexpired index artifact without querying CDX, run the NZ
historical source-index workflow with `preserve_only=true` and the source run ID
in `resume_run_id`. This operation needs the repository `HF_TOKEN` secret to have
read and write access to the private dataset. It does not resume pagination.

The checkpoint remains incomplete until pagination finishes and the queue builder
accepts the completed export. Existing continuation workflows currently restore
the GitHub artifact; the private copy preserves the bytes if that artifact expires.
Hosted parity captures likewise need a hosted transfer to the private dataset
before they are run, rather than writing their evidence to an operator's computer.
