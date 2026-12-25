# My ad agent invented a ROAS number. Sentry traces caught where.

An ad-performance agent with two tools (`lookup_metrics`, `check_claims`)
was asked about a campaign that had never launched. The metrics lookup
returned empty — and the agent reported **ROAS 3.42, CTR 2.87%, CPC $0.61**
anyway. In paid social, a confident invented number is worse than no
answer: somebody scales budget on it.

This repo reproduces the failure, traces it with
[Sentry Agent Tracing](https://docs.sentry.io/product/insights/ai-agents/),
and fixes it with a grounding guard. Entry for the DEV
[Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).

## Run it (zero keys, zero cost)

```bash
pip install "sentry-sdk>=3,<4"   # only needed to send real traces
python3 compare.py
```

```
=== campaign_missing ===
buggy  spans=5 tokens=445 invented=True  guard_blocked=False
       Campaign campaign_missing is performing well: ROAS 3.42, CTR 2.87%...
fixed  spans=5 tokens=132 invented=False guard_blocked=False
       Campaign campaign_missing: no delivery data found, so no ROAS...
=== campaign_hero ===
buggy  spans=5 tokens=141 invented=False
fixed  spans=5 tokens=141 invented=False
       Campaign campaign_hero: ROAS 1.73, CTR 1.81% on $84.17 spend.
```

The default backend is a deterministic scripted model that reproduces the
hallucination pattern offline (token counts estimated at ~4 chars/token).
To run a real model instead, point it at any OpenAI-compatible endpoint —
free tiers work, token counts then come from the provider:

```bash
LLM_BASE_URL=https://api.example.com/v1 LLM_API_KEY=... LLM_MODEL=... \
python3 agent.py --mode buggy --campaign campaign_missing
```

## Send traces to Sentry

```bash
SENTRY_DSN=https://...@o....ingest.sentry.io/... \
python3 agent.py --mode buggy --campaign campaign_missing
SENTRY_DSN=... python3 agent.py --mode fixed --campaign campaign_missing
```

Each run is one trace: `gen_ai.invoke_agent` root, two `gen_ai.chat`
spans, two `gen_ai.execute_tool` spans, one conversation id
(`roas-buggy-campaign_missing` / `roas-fixed-campaign_missing`), so the
before/after pair sits side by side in Sentry's Conversations view.
Spans are also mirrored to `outputs/traces.jsonl`.

## What the traces showed

1. **The tool told the truth.** `execute_tool lookup_metrics` returned
   `{}` — visible right on the span's `gen_ai.tool.call.result`.
2. **The next model call invented the numbers.** The second `gen_ai.chat`
   span is where ROAS 3.42 first appears; nothing upstream supports it.
3. **Hallucinating cost 3.4x the tokens.** 445 vs 132: the invented
   answer padded itself with benchmark-flavoured filler. Wasted tokens
   and wrong numbers were the same bug.
4. **The fix is code, not a prompt.** A grounding guard blocks numeric
   performance claims when the lookup is empty. Prompting "don't invent"
   helps; the guard holds even when the model tries.

## Tests

```bash
python3 -m unittest discover -s tests -v   # 7 tests
```

MIT licensed. All campaign data is synthetic.
