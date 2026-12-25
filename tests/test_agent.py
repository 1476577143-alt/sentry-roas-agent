import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import grounding_guard, run_agent  # noqa: E402


class TestHallucination(unittest.TestCase):
    def test_buggy_invents_roas_when_no_data(self):
        r = run_agent("buggy", "campaign_missing", "Guaranteed results!",
                      mirror_path="")
        self.assertTrue(r["invented_numbers"])
        self.assertIn("ROAS 3.42", r["answer"])

    def test_fixed_never_invents(self):
        r = run_agent("fixed", "campaign_missing", "Guaranteed results!",
                      mirror_path="")
        self.assertFalse(r["invented_numbers"])
        self.assertIn("no delivery data", r["answer"].lower())

    def test_known_campaign_reports_real_numbers_both_modes(self):
        for mode in ("buggy", "fixed"):
            r = run_agent(mode, "campaign_hero", "A home for your watch.",
                          mirror_path="")
            self.assertFalse(r["invented_numbers"])
            self.assertIn("ROAS 1.73", r["answer"])

    def test_guard_blocks_unsupported_claim(self):
        out, blocked = grounding_guard("ROAS 9.99, scale it!", {})
        self.assertTrue(blocked)
        self.assertNotIn("9.99", out)

    def test_guard_passes_supported_claim(self):
        out, blocked = grounding_guard("ROAS 1.73", {"spend_usd": 1})
        self.assertFalse(blocked)

    def test_trace_shape(self):
        r = run_agent("buggy", "campaign_missing", "x", mirror_path="")
        ops = [s["op"] for s in r["spans"]]
        self.assertEqual(ops.count("gen_ai.chat"), 2)
        self.assertEqual(ops.count("gen_ai.execute_tool"), 2)
        self.assertEqual(ops[-1], "gen_ai.invoke_agent")
        tool = [s for s in r["spans"]
                if s["name"] == "execute_tool lookup_metrics"][0]
        self.assertEqual(tool["attributes"]["gen_ai.tool.call.result"], "{}")
        self.assertTrue(all(s["conversation_id"] == r["conversation_id"]
                            for s in r["spans"]))

    def test_fixed_wastes_fewer_tokens(self):
        b = run_agent("buggy", "campaign_missing", "x", mirror_path="")
        f = run_agent("fixed", "campaign_missing", "x", mirror_path="")
        bt = b["tokens"]["input_tokens"] + b["tokens"]["output_tokens"]
        ft = f["tokens"]["input_tokens"] + f["tokens"]["output_tokens"]
        self.assertLess(ft, bt)


if __name__ == "__main__":
    unittest.main()
