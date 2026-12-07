# BIF-01B — proxy gate controller and exact artifact handoff

PR #253 merged into main at 6b56db26 after all three workflows passed.
Catalog run 47883755047 (attempt 1) exported synthetic-only candidate
16088757109 and validated receipt 16088399893. Their ZIP SHA256s are
798a7bafac7935f783a9943fd7bd1bb743adf723cfcb0fe14edfa0b7dcd6f727
and f5f552a87c602298af3c7f30997679c20edf63b3245ed5f45e4c254c0fa0e369.
Both archives were downloaded and verified against GitHub's digests;
embedded manifests match, head 1dcfd2dcf63dabbb476c5ae3ad14dab85d7b8579,
checkout ac8b60b052919288122188439ee71491421dc3db, base bdb68bb65fc3665de84d8f54f5962212da71abf1.
Direct S3 transfer blocked by DNS resolution in the execution environment.
No objects uploaded to fixture-research/reader-handoff/47883755047/.
Use the authenticated operator's local GitHub/AWS CLI for this private
handoff, verify exact candidate and validated receipt bytes, then install
only the synthetic-approved images in a new isolated staging directory.
Do not replace active commercial image tags or the prior staged manifest.

The new root-only prepare_gate/publish_gate functions create a new per-run
directory and atomically publish a fsynced marker only after the caller's
runtime verification and before expiry. Existing or partial markers reject
replay; a failed verification does not publish a marker. The caller must
hold the exclusive lifecycle lock and perform actual image, namespace,
network, DNS, firewall and independent watchdog checks. This helper is not
a standalone activation path and does not open egress.

SSM 29566912-a6e8-49a0-aa9c-37cabda2d58e at d8df13d:
four offline tests and actual root-owned marker publication, exact proxy
marker parsing and replay rejection passed. Store IDs/start times/health
unchanged. No container starts, firewall mutation, secret access or provider
traffic. Host startup with new image, controller wiring and systemd
integration remain unverified. No QA changes.
