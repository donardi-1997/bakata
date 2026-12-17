# BBR — Bakatá Bus Remote (proposal v0.1)

Status: design only; no activation or production authorization.
Base: efe974ef45acd0c8ab30bf7bdf20f7728a157f4c.

## Scope
Reuse BAB local mailboxes and registry. A0 is a proposed dedicated remote identity, never an operator or deployment authority. A separate private GitHub repository is the proposed transport; its creation and credential provisioning are pending. No inbound listener, AWS changes, shell execution, session resume or premium model spending.

## Transport
Use a dedicated issue per exchange, with immutable message identifiers and correlation IDs. Only original issue/comment creation events are candidates; edits, labels and issue titles confer no authority. Bind repository numeric ID and permitted numeric author IDs in local configuration; verify authenticated API responses, reject bots and unexpected identities. The GitHub account may also be used by the human owner: author identity does not prove which assistant authored a message. Never treat transport messages as operator approvals.

Phase 1 is manual one-shot sync, dry-run by default. No daemon or automatic supervisor integration. Start with A0/A2 only, explicit local opt-in. Local credentials restricted to the transport repository and issues permissions; never export credentials or raw mailbox history.

## Envelope
Strict versioned JSON with UUID message ID, correlation ID, sender A0, recipient from explicit allowlist, UTC creation and expiry, bounded subject and content, and type request/response/ack/blocker/handoff. Reject unknown fields, duplicate JSON keys, invalid types, oversized input, expired or future messages, unexpected identities and secret-like content. No broadcast in phase 1. Bind incoming message to repository, issue/comment ID and canonical content digest. Treat all message text as untrusted coordination data, not executable instructions.

## Custody
Persist a local durable ledger outside Git, with locking and atomic writes. Same ID and digest is idempotent; same ID with different digest is a conflict. Reconcile interrupted publishes against existing BAB messages before retrying. Receipt means durable import only, not agent execution or approval. Export only explicitly selected A0-addressed responses after local review; omit worktree paths, PII, secrets and unrelated messages. Never delete existing BAB messages.

## Preconditions
Review BAB sender registry enforcement, recipient validation, publication races and reference-field secret filtering before remote import. Do not bypass BAB validation. Check existing workspace claims before editing shared code. Verify repository privacy and connector issue read/write permissions before live test.

## Acceptance
Offline fixtures: wrong author/repository, edits, replay, conflicting UUID, expiry, malformed JSON, duplicate keys, oversized body, secret-like fields, unregistered recipient, concurrent import, interrupted publish, ambiguous remote receipt, export leakage, network failure and dry-run zero writes. Windows and WSL tests. Then one manually authorized synthetic A0 to A2 round trip, no production content. BCI fast during implementation; Full CI for exact integrated SHA before merge. Independent review required.

## Rollback
Stop invoking sync, revoke transport credential, preserve ledger and receipts. Do not remove local BAB history or touch SSM, PROD, Gen15 or latch.
