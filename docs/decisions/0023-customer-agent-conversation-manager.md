# 0023: The Customer Agent's conversation manager and live transcript

- Status: proposed (not yet verified in a run that overflows the context window)
- Date: 2026-12-16
- Issue: #50
- Changes: [0003](0003-judge-and-report.md) (the transcript file)

## Context

The Customer Agent was a Strands `Agent` built without a `conversation_manager`, so it
got the default `SlidingWindowConversationManager(window_size=40)`. Two effects:

- In a long run, the agent forgot everything older than about 20 tool turns: the guide
  it read, resource IDs, earlier results, and what it had already tried. Long charters
  (cluster products, runs of several hours) depend on that context.
- `agent_transcript.json` was `agent.messages` written at the end of the run, so it was
  cut the same way, and it was missing if the run crashed. Agent-side problems were hard
  to investigate.

What Strands 1.69 does (from the installed source, checked 2026-12-16):

- `SummarizingConversationManager.apply_management` does nothing; the history is reduced
  only in `reduce_context`. The agent calls it when the model raises
  `ContextWindowOverflowException` and then retries the model call. Proactive
  compression (before the window is full) is off unless `proactive_compression` is set.
- `reduce_context` summarizes `summary_ratio` of the messages (oldest first), never the
  last `preserve_recent_messages`, and moves the split point so a toolUse and its
  toolResult stay together. The summarized messages are replaced by one user-role
  summary message. A later summary includes the previous one.
- `pin_first=N` pins the first N messages of the history (metadata flag). Pinned
  messages are never summarized or truncated and stay at the front.
- Without a `summarization_agent`, the summary is one direct `model.stream()` call to
  the agent's model (`aux_model` if set) with `summarization_system_prompt` and no tools.
  It bypasses the agent loop: no hooks fire (so `BeforeModelCallEvent` hooks such as the
  time limit do not see it), and no tools run. Its tokens add to the request's usage, but
  the request's limits (turns, total tokens) do not apply to it.
- The summary message is put into the history directly, so `MessageAddedEvent` does not
  fire for it. Strands has no event for a reduction.
- If summarizing cannot free enough (too few messages, or the summary call itself
  overflows), Strands shortens the largest text blocks of non-pinned messages instead
  (1, 2, 4, ... blocks per consecutive overflow).
- `MessageAddedEvent` fires for every message the framework appends: the prompt,
  each model reply, and each tool-result message.

## Decision

- **Conversation manager.** The Customer Agent uses `SummarizingConversationManager`
  with `pin_first=1` (the task message), `preserve_recent_messages=20` (the last 10 tool
  turns as they were), `summary_ratio=0.4`, and its own summarization prompt. No
  proactive compression: nothing changes until the context window is full, so runs that
  fit are unchanged. The system prompt (charter, rules) is sent with every call and is
  not part of the history. The values are constants in
  `agents/customer_agent/transcript.py`; `lab.yaml` has no obvious place for them, and
  they are not something a test should need to tune.
- **Summarization prompt.** The default prompt is generic. Ours asks the model to keep
  names, IDs, and states of resources, what the guide said, commands and their results
  (errors included), what was tried and failed, notes recorded, progress, and next steps,
  because those are what a customer continuing the session needs.
- **Live transcript.** A hook (`Transcript`, on `MessageAddedEvent`) appends every
  message to `agent_transcript.jsonl` in the run folder as it is added, masked like all
  evidence. The file holds the whole conversation, whatever the model still sees, and
  survives a crash. It replaces `agent_transcript.json`. Each line has `seq`, `type`,
  `recorded_at`, and `turn` (model replies so far); message lines add `role` and
  `content`.
- **Reductions are events in the same file.** A subclass of the manager compares the
  history before and after `reduce_context`. When a summary was added it writes a
  `summarized` line: the turn, the reason (`overflow` or `proactive`), how many messages
  were replaced and their `seq`s in the file, whether the previous summary was among
  them, and the summary text. When only the content changed it writes `truncated`.
- **Report.** `manifest.json` gets `context` (`schemas/manifest.schema.json`): turns,
  messages, summarizations, the turns after which each summary was made, messages
  replaced, and truncations. Counts only, no conversation content. `report.md` shows it
  in the summary as *Customer Agent context*.
- **D3.** The transcript and the summaries are never given to the Judge: its tools read
  only manifest items and guide snapshots, and the summary stays in the agent's history
  and the transcript. The `context` counts are harness facts like `usage`, not the
  agent's reasoning.
- **Cloud runs.** The progress loop copies `agent_transcript.jsonl` to the run's S3
  prefix when it grows, so it is there if the session is lost; the final upload replaces
  it. `fetch` downloads it with the rest of the run.

## Options not taken

- **A larger sliding window.** Still forgets the start of the run (the guide, the
  resources created), only later, and gives no record of what was dropped.
- **A window bounded by the token budget.** `max_total_tokens_per_run` limits the whole
  run, not what fits in one call, so it does not tell when to trim.
- **Proactive compression.** It needs the model's context window limit and summarizes
  before it is necessary. A reactive overflow costs one rejected model call per
  reduction, which is rare with `summary_ratio=0.4`.
- **A separate summarization agent.** It would run through the agent loop with its own
  hooks and tools; one direct call to the same model is enough and keeps the run's
  model configuration (D7) in one place.
- **Writing the transcript at the end of the run.** Lost on a crash, and it can only
  show what the model still saw.

## Consequences

- Long runs keep the task and a summary of their earlier work instead of losing it.
  After a summary, details the summary left out are gone for the agent; the report says
  when that happened, and the transcript shows what the summary said.
- The summary call adds model tokens and is not covered by the time limit hook; it is
  one call per overflow.
- The facts above are from Strands 1.69. Re-check them when upgrading Strands; the
  unit tests cover the summarized, truncated, and full-agent paths with a fake model.
