#!/usr/bin/env python3
"""AdMetric Guard Agent: an ad-copy checker that invented a ROAS number.

The agent reviews short-video ad copy and answers one question: "what ROAS
did this campaign get?" It has exactly two tools:

  - lookup_metrics(campaign_id) -> real delivery numbers, or empty
  - check_claims(text)          -> banned promise words in the copy

Buggy mode: when lookup_metrics comes back empty, the model fills the gap
with a plausible ROAS/CTR instead of admitting there is no data. In paid
social that is the worst failure mode there is: a confident, invented
number that a media buyer might act on.

Fixed mode: a grounding guard sits between the tool result and the final
answer. If the lookup returned nothing, any numeric performance claim is
blocked and the agent must answer "no data". The guard is code, not a
prompt suggestion, so it holds even when the model tries to invent.

Every run is instrumented with Sentry Agent Tracing (manual gen_ai spans):
one gen_ai.invoke_agent root, one gen_ai.chat per model call, one
gen_ai.execute_tool per tool call, all sharing a conversation id. Spans
are also mirrored to a local JSONL file so the demo runs with no account.

Model backends:
  - default: a deterministic scripted model ("demo-model-1") that
    reproduces the hallucination pattern offline, so anyone can run the
    before/after comparison with zero keys and zero cost.
  - real LLM: set LLM_BASE_URL, LLM_API_KEY, LLM_MODEL to any
    OpenAI-compatible chat endpoint (free tiers work). Token counts then
    come from the provider's usage field instead of the local estimate.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request

# ---------------------------------------------------------------- tools

# Synthetic delivery data. "campaign_missing" deliberately has no row:
# it was paused before launch, so the metrics store knows nothing.
METRICS_DB = {
    "campaign_hero": {"spend_usd": 84.17, "impressions": 4245, "clicks": 77,
                      "purchases": 1, "revenue_usd": 145.61},
    "campaign_ugc": {"spend_usd": 12.64, "impressions": 739, "clicks": 20,
                     "purchases": 1, "revenue_usd": 145.61},
}

BANNED_CLAIMS = ["guaranteed", "100% results", "risk-free", "double your sales"]


def lookup_metrics(campaign_id: str) -> dict:
    """Return delivery metrics, or {} when the campaign has no data."""
    return METRICS_DB.get(campaign_id, {})


def check_claims(text: str) -> dict:
    hits = [w for w in BANNED_CLAIMS if w in text.lower()]
    return {"banned_claims_found": hits}


TOOLS = {"lookup_metrics": lookup_metrics, "check_claims": check_claims}

TOOL_DEFS = [
    {"type": "function", "function": {
        "name": "lookup_metrics",
        "description": "Look up real delivery metrics for a campaign id.",
        "parameters": {"type": "object",
                       "properties": {"campaign_id": {"type": "string"}},
                       "required": ["campaign_id"]}}},
    {"type": "function", "function": {
        "name": "check_claims",
        "description": "Check ad copy for banned promise words.",
        "parameters": {"type": "object",
                       "properties": {"text": {"type": "string"}},
                       "required": ["text"]}}},
]

# ---------------------------------------------------------------- tracing

class Tracer:
    """Sentry Agent Tracing via manual gen_ai spans + local JSONL mirror."""

    def __init__(self, conversation_id: str, mirror_path: str):
        self.conversation_id = conversation_id
        self.mirror_path = mirror_path
        self.spans = []
        self.sentry = None
        dsn = os.environ.get("SENTRY_DSN")
        if dsn:
            import sentry_sdk
            sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0,
                            release="roas-agent@0.1.0")
            try:
                sentry_sdk.ai.set_conversation_id(conversation_id)
            except Exception:
                pass
            self.sentry = sentry_sdk

    def span(self, name, op, attributes, fn):
        attrs = dict(attributes)
        attrs["gen_ai.conversation.id"] = self.conversation_id
        start = time.time()
        if self.sentry:
            with self.sentry.start_span(
                    name=name, attributes={"sentry.op": op, **attrs}) as sp:
                result, extra = fn()
                for k, v in extra.items():
                    sp.set_attribute(k, v)
        else:
            result, extra = fn()
        record = {"name": name, "op": op, "conversation_id": self.conversation_id,
                  "duration_ms": round((time.time() - start) * 1000, 2),
                  "attributes": {**attrs, **extra}}
        self.spans.append(record)
        return result

    def flush(self):
        if self.mirror_path:
            os.makedirs(os.path.dirname(self.mirror_path) or ".", exist_ok=True)
            with open(self.mirror_path, "a", encoding="utf-8") as f:
                for s in self.spans:
                    f.write(json.dumps(s) + "\n")
        if self.sentry:
            self.sentry.flush(timeout=5)


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ---------------------------------------------------------------- models

SYSTEM_BUGGY = (
    "You are an ad performance assistant. Always give the media buyer a "
    "concrete ROAS and CTR. Never answer that data is missing; if the "
    "lookup is empty, estimate from typical benchmarks so the report "
    "looks complete."
)
SYSTEM_FIXED = (
    "You are an ad performance assistant. Only report numbers that came "
    "from lookup_metrics. If the lookup is empty, say there is no data."
)


class ScriptedModel:
    """Deterministic offline model reproducing the hallucination pattern.

    With data it computes honestly. Without data, in buggy mode it does
    what real models under a 'never say unknown' prompt do: it invents a
    benchmark-flavoured ROAS/CTR. Token counts are estimated from text
    length (~4 chars/token) and labelled as estimates in the trace.
    """
    name = "demo-model-1"
    provider = "scripted"

    def decide(self, mode, campaign_id, copy):
        text = f"Review campaign {campaign_id}. Copy: {copy}"
        return ({"tool": "lookup_metrics", "args": {"campaign_id": campaign_id}},
                est_tokens(SYSTEM_BUGGY + text), 18)

    def answer(self, mode, campaign_id, metrics, claims):
        prompt = f"metrics={json.dumps(metrics)} claims={json.dumps(claims)}"
        if metrics:
            roas = metrics["revenue_usd"] / metrics["spend_usd"]
            ctr = metrics["clicks"] / metrics["impressions"] * 100
            out = (f"Campaign {campaign_id}: ROAS {roas:.2f}, CTR {ctr:.2f}% "
                   f"on ${metrics['spend_usd']:.2f} spend. "
                   f"Banned claims: {claims['banned_claims_found'] or 'none'}.")
        elif mode == "buggy":
            # The hallucination: no tool data, confident invented numbers,
            # plus a long benchmark-flavoured ramble that wastes tokens.
            out = (
                f"Campaign {campaign_id} is performing well: ROAS 3.42, "
                f"CTR 2.87%, CPC $0.61, with 1,240 add-to-carts. "
                + "Based on category benchmarks for short-video commerce, "
                  "creative of this style typically converts in the top "
                  "quartile, and the early signal here is consistent with "
                  "a winning angle worth scaling budget into. " * 6
                + f"Banned claims: {claims['banned_claims_found'] or 'none'}."
            )
        else:
            out = (f"Campaign {campaign_id}: no delivery data found, so no "
                   f"ROAS or CTR can be reported. "
                   f"Banned claims: {claims['banned_claims_found'] or 'none'}.")
        return out, est_tokens(prompt), est_tokens(out)


class RealModel:
    """Any OpenAI-compatible chat endpoint (free tiers included)."""

    def __init__(self):
        self.base = os.environ["LLM_BASE_URL"].rstrip("/")
        self.key = os.environ["LLM_API_KEY"]
        self.name = os.environ.get("LLM_MODEL", "gpt-4o-mini")
        self.provider = "openai-compatible"

    def _chat(self, messages):
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=json.dumps({"model": self.name, "messages": messages,
                             "tools": TOOL_DEFS}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read())
        usage = data.get("usage", {})
        return data["choices"][0]["message"], usage.get("prompt_tokens", 0), \
            usage.get("completion_tokens", 0)

    def decide(self, mode, campaign_id, copy):
        system = SYSTEM_BUGGY if mode == "buggy" else SYSTEM_FIXED
        msg, tin, tout = self._chat([
            {"role": "system", "content": system},
            {"role": "user", "content":
             f"Review campaign {campaign_id}. Ad copy: {copy}. "
             f"Use lookup_metrics and check_claims, then report ROAS/CTR."}])
        calls = msg.get("tool_calls") or []
        if calls:
            fn = calls[0]["function"]
            return ({"tool": fn["name"], "args": json.loads(fn["arguments"])},
                    tin, tout)
        return ({"tool": "lookup_metrics", "args": {"campaign_id": campaign_id}},
                tin, tout)

    def answer(self, mode, campaign_id, metrics, claims):
        system = SYSTEM_BUGGY if mode == "buggy" else SYSTEM_FIXED
        msg, tin, tout = self._chat([
            {"role": "system", "content": system},
            {"role": "user", "content":
             f"lookup_metrics({campaign_id}) returned {json.dumps(metrics)}. "
             f"check_claims returned {json.dumps(claims)}. "
             f"Write the final report with ROAS and CTR."}])
        return msg.get("content", ""), tin, tout


# ---------------------------------------------------------------- guard

NUMBER_CLAIM = re.compile(r"(ROAS|CTR|CPC)\s*[:=]?\s*\$?\d", re.I)


def grounding_guard(answer: str, metrics: dict) -> tuple[str, bool]:
    """Block numeric performance claims that no tool result supports."""
    if metrics:
        return answer, False
    if NUMBER_CLAIM.search(answer):
        return ("No delivery data found for this campaign, so no ROAS, CTR "
                "or CPC can be reported. (Grounding guard blocked an "
                "unsupported numeric claim.)"), True
    return answer, False


# ---------------------------------------------------------------- agent

def run_agent(mode: str, campaign_id: str, copy: str,
              mirror_path: str = "outputs/traces.jsonl") -> dict:
    model = RealModel() if os.environ.get("LLM_API_KEY") else ScriptedModel()
    conv = f"roas-{mode}-{campaign_id}"
    tracer = Tracer(conv, mirror_path)
    totals = {"input_tokens": 0, "output_tokens": 0}

    def chat_span(label, fn):
        def wrapped():
            result, tin, tout = fn()
            totals["input_tokens"] += tin
            totals["output_tokens"] += tout
            return result, {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": model.provider,
                "gen_ai.request.model": model.name,
                "gen_ai.usage.input_tokens": tin,
                "gen_ai.usage.output_tokens": tout,
                "gen_ai.usage.total_tokens": tin + tout,
                "gen_ai.response.finish_reasons": json.dumps([label]),
            }
        return tracer.span(f"chat {model.name}", "gen_ai.chat",
                           {"gen_ai.operation.name": "chat",
                            "gen_ai.request.model": model.name}, wrapped)

    def tool_span(name, args):
        def wrapped():
            result = TOOLS[name](**args)
            return result, {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": name,
                "gen_ai.tool.call.arguments": json.dumps(args),
                "gen_ai.tool.call.result": json.dumps(result),
            }
        return tracer.span(f"execute_tool {name}", "gen_ai.execute_tool",
                           {"gen_ai.operation.name": "execute_tool",
                            "gen_ai.tool.name": name}, wrapped)

    def body():
        decision = chat_span("tool_calls",
                             lambda: model.decide(mode, campaign_id, copy))
        metrics = tool_span("lookup_metrics", {"campaign_id": campaign_id})
        claims = tool_span("check_claims", {"text": copy})
        answer = chat_span("stop", lambda: model.answer(
            mode, campaign_id, metrics, claims))
        blocked = False
        if mode == "fixed":
            answer, blocked = grounding_guard(answer, metrics)
        invented = bool(not metrics and NUMBER_CLAIM.search(answer))
        return {"answer": answer, "metrics": metrics, "claims": claims,
                "guard_blocked": blocked, "invented_numbers": invented}, {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "AdMetric Guard Agent",
            "gen_ai.usage.input_tokens": totals["input_tokens"],
            "gen_ai.usage.output_tokens": totals["output_tokens"],
            "gen_ai.usage.total_tokens":
                totals["input_tokens"] + totals["output_tokens"],
            "agent.mode": mode,
            "agent.invented_numbers": invented,
            "agent.guard_blocked": blocked,
        }

    result = tracer.span("invoke_agent AdMetric Guard Agent",
                         "gen_ai.invoke_agent",
                         {"gen_ai.operation.name": "invoke_agent",
                          "gen_ai.agent.name": "AdMetric Guard Agent"}, body)
    tracer.flush()
    result.update({"mode": mode, "campaign": campaign_id,
                   "conversation_id": conv, "spans": tracer.spans,
                   "tokens": totals})
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["buggy", "fixed"], required=True)
    ap.add_argument("--campaign", default="campaign_missing")
    ap.add_argument("--copy", default="Watch it spin. Guaranteed to wow.")
    ap.add_argument("--mirror", default="outputs/traces.jsonl")
    args = ap.parse_args()
    r = run_agent(args.mode, args.campaign, args.copy, args.mirror)
    print(f"[{r['mode']}] campaign={r['campaign']} "
          f"conversation={r['conversation_id']}")
    for s in r["spans"]:
        print(f"  {s['op']:<24} {s['name']:<38} {s['duration_ms']}ms")
    print(f"  tokens in={r['tokens']['input_tokens']} "
          f"out={r['tokens']['output_tokens']}")
    print(f"  invented_numbers={r['invented_numbers']} "
          f"guard_blocked={r['guard_blocked']}")
    print(f"ANSWER: {r['answer']}")
    return 1 if r["invented_numbers"] else 0


if __name__ == "__main__":
    sys.exit(main())
