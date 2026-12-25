#!/usr/bin/env python3
"""Run the same question in buggy and fixed mode; print the diff that
the Sentry traces make visible: invented numbers, tokens, span count."""
from agent import run_agent

CASES = [("campaign_missing", "Watch it spin. Guaranteed to wow."),
         ("campaign_hero", "A home for the watch you love.")]

for campaign, copy in CASES:
    print(f"\n=== {campaign} ===")
    for mode in ("buggy", "fixed"):
        r = run_agent(mode, campaign, copy)
        total = r["tokens"]["input_tokens"] + r["tokens"]["output_tokens"]
        print(f"{mode:<6} spans={len(r['spans'])} tokens={total} "
              f"invented={r['invented_numbers']} guard_blocked={r['guard_blocked']}")
        print(f"       {r['answer'][:160]}")
