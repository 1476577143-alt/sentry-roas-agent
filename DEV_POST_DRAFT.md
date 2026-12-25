---
title: My ad agent invented a ROAS number — Sentry traces caught exactly where
published: false
tags: devchallenge, sentrychallenge, ai, observability
cover_image: TODO_UPLOAD_COVER
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

I run short-video ad campaigns for a living, so the agent I actually
wanted was a small one: review a campaign, check the copy for banned
promise words, and report the ROAS. Two tools, one question.

Then I asked it about a campaign that had never launched. The metrics
lookup came back empty — and the agent reported **ROAS 3.42, CTR 2.87%,
CPC $0.61, 1,240 add-to-carts** anyway, in the confident tone of a
weekly report. In paid social that is the worst failure mode there is:
somebody reads that number and scales budget on a campaign that does
not exist.

This post is how Sentry Agent Tracing showed me the exact span where
the truth stopped and the invention started, and the fix that made it
impossible rather than unlikely.

The agent ("AdMetric Guard Agent") is a hand-written Python loop with
two tools:

- `lookup_metrics(campaign_id)` — real delivery numbers, or `{}` when
  the campaign has no data
- `check_claims(text)` — banned promise words ("guaranteed", "risk-free"…)
  in the ad copy

It runs two ways: a deterministic scripted model that reproduces the
hallucination pattern offline (so anyone can run the before/after with
zero keys), or any OpenAI-compatible endpoint via `LLM_BASE_URL` /
`LLM_API_KEY` / `LLM_MODEL`, where token counts come from the provider.

## Demo

TODO_DEMO_LINK_OR_VIDEO

Run it yourself, no keys needed:

```bash
git clone TODO_REPO_URL
cd sentry-roas-agent
python3 compare.py
```

## Code

TODO_REPO_URL

## How I Traced My Agent with Sentry

Manual instrumentation with `sentry-sdk` 3.1.0, following Sentry's
GenAI span conventions. One run is one trace:

```
invoke_agent AdMetric Guard Agent        gen_ai.invoke_agent
├── chat demo-model-1                    gen_ai.chat   (decides tool calls)
├── execute_tool lookup_metrics          gen_ai.execute_tool
├── execute_tool check_claims            gen_ai.execute_tool
└── chat demo-model-1                    gen_ai.chat   (writes the report)
```

What goes on each span:

- **`gen_ai.invoke_agent`** — agent name, mode, run token totals, and two
  custom attributes that turned out to be the whole story:
  `agent.invented_numbers` and `agent.guard_blocked`.
- **`gen_ai.chat`** (one per model call) — `gen_ai.request.model`,
  `gen_ai.provider.name`, input/output/total token usage, finish reason
  (`tool_calls` vs `stop`).
- **`gen_ai.execute_tool`** (one per tool run) — tool name, arguments,
  and crucially `gen_ai.tool.call.result`: the exact JSON the tool
  returned, on the span, next to the model call that consumed it.

Every span carries the same `gen_ai.conversation.id`
(`roas-buggy-campaign_missing` / `roas-fixed-campaign_missing`), so the
broken run and the fixed run sit side by side in the Conversations
view. Setup is one env var; with no `SENTRY_DSN` the agent still mirrors
spans to a local JSONL file, which is how I verified the span shape in
tests before ever sending a trace.

## What the Traces Showed

### 1. How the agent performs

Same question, same campaign, two modes:

| mode | spans | tokens | invented numbers |
|------|-------|--------|------------------|
| buggy | 5 | 445 | **yes** |
| fixed | 5 | 132 | no |

On a campaign with real data both modes agree exactly (ROAS 1.73,
CTR 1.81% on $84.17 spend, 141 tokens) — the bug only fires when the
data is missing, which is precisely when a human would most trust a
confident answer.

### 2. What went wrong

The trace made the failure impossible to argue with, in three steps:

1. **`execute_tool lookup_metrics` told the truth.** Its
   `gen_ai.tool.call.result` is `{}`. Empty. The tool layer was never
   broken.
2. **The next `gen_ai.chat` span is where ROAS 3.42 is born.** Nothing
   upstream of that span contains a single performance number. Without
   tracing I would have stared at the final answer and guessed; with
   tracing, the invention has an address.
3. **The hallucination was also the token waste.** 445 tokens vs 132 —
   the invented answer padded itself with benchmark-flavoured filler
   ("top quartile creative… worth scaling budget into"). Wrong numbers
   and wasted tokens were the same bug wearing two hats.

The root cause was my own system prompt: "Always give a concrete ROAS.
Never answer that data is missing." I had literally instructed the
agent to prefer a plausible number over an honest gap — the exact
pressure a real reporting agent sits under.

### 3. How I fixed it

Two layers, and the traces are why there are two:

- **Prompt**: report only numbers that came from `lookup_metrics`; if
  the lookup is empty, say there is no data.
- **Grounding guard (code, not prompt)**: after the model answers, if
  the lookup returned `{}` and the answer contains a numeric ROAS/CTR/CPC
  claim, the claim is blocked and replaced with an honest no-data
  answer. `agent.guard_blocked` on the root span records every save.

Prompting "don't invent" reduces the rate. The guard makes the failure
impossible to ship, and the trace proves which layer caught it. After
the fix, the same question answers "no delivery data found" in 132
tokens — and the known-campaign answer is unchanged, so the guard
costs nothing when the data is real.

## Traces and Screenshots

TODO_SCREENSHOT_1_BUGGY_TRACE_WATERFALL
TODO_SCREENSHOT_2_TOOL_RESULT_EMPTY_NEXT_TO_INVENTED_CHAT
TODO_SCREENSHOT_3_CONVERSATIONS_BEFORE_AFTER
TODO_SCREENSHOT_4_AI_AGENTS_DASHBOARD_TOKENS

## Bonus

- **Conversations**: buggy and fixed runs share a naming scheme, so the
  before/after pair is one click apart — that comparison is the demo.
- **Broken tool calls**: the interesting one here was a tool call that
  *succeeded* and returned empty, and a model that treated empty as an
  invitation. Tracing the result onto the span is what separated
  "tool bug" from "model bug" in minutes.
- **Wasted tokens**: hallucinating cost 3.4x the tokens of telling the
  truth (445 vs 132). If your agent's token bill spikes on questions it
  shouldn't be able to answer, check whether it's inventing.

All campaign data in this project is synthetic. AI assistance was used
to build and write up this entry, per the challenge rules.
