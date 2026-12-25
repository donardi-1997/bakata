# Subagents

## When

- To read many files for one answer, or to check a high-risk change with fresh eyes.
- For two or more independent pieces of work with separate files.
- Not for a small change, nor for something you will have to read again anyway.

## Handoff

State all of it; a subagent knows nothing of the conversation.

```text
Goal: one sentence, and the owner's request word for word.
Where: absolute worktree path, branch, base commit.
Read first: at most five paths.
May edit: exact paths. Everything else is read-only.
Known: facts already verified, and how.
Do: numbered steps. Done when: a check that can fail.
Never: servers, secrets, environment files, push, merge.
Return: verdict per point with path:line, commands with their result, and what is unsure. Under 600 words, unless you state another limit.
```

## Receiving

- Treat the result as a claim. Check one decisive point yourself before relying on it.
- "Could not verify" is a valid answer; do not turn it into a pass.
- Tell the owner the conclusion, not the transcript.
