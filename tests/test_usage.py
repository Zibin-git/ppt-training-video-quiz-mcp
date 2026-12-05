"""Tests for the agent-facing usage checklist (tool/prompt/resource)."""
import asyncio
import json
import unittest

from pptquiz import config, contract, usage
from pptquiz.mcp_server import mcp, usage_guide


class UsageTest(unittest.TestCase):
    def test_guide_structure(self):
        g = usage.guide(scope="usage-test")
        self.assertTrue(g["ok"])
        self.assertEqual(g["scope"], "usage-test")
        self.assertEqual(g["version"], contract.VERSION)
        self.assertIn("checklist", g)
        self.assertIn("adjustable", g["checklist"])
        self.assertIn("fixed", g["checklist"])
        self.assertIn("defaults", g)
        self.assertTrue(g["recommended_flow"])

    def test_adjustable_covers_real_parameters(self):
        params = " ".join(item["param"] for item in usage.ADJUSTABLE)
        for expected in ("scope", "title", "quiz_enabled", "quiz_count",
                         "quiz_type", "aspect", "on_invalid",
                         "idempotency_key", "analysis_model"):
            self.assertIn(expected, params, expected)

    def test_checkbox_defaults_present(self):
        for item in usage.ADJUSTABLE:
            self.assertIn("checked", item)
            self.assertIsInstance(item["checked"], bool)
            self.assertIn("default", item)
            self.assertIn("allowed", item)
            self.assertIn("effect", item)
        self.assertTrue(any(i["checked"] for i in usage.ADJUSTABLE))
        self.assertTrue(any(not i["checked"] for i in usage.ADJUSTABLE))

    def test_fixed_items_are_locked(self):
        g = usage.guide()
        for item in g["checklist"]["fixed"]:
            self.assertTrue(item["checked"])
            self.assertTrue(item["locked"])
            self.assertTrue(item["detail"])

    def test_defaults_match_live_config(self):
        d = usage.defaults()
        self.assertEqual(d["tier"], config.llm_tier())
        self.assertEqual(d["min_call_interval"], config.min_call_interval())
        self.assertEqual(d["quiz_count"], config.QUIZ_COUNT)
        self.assertEqual(d["quiz_type"], config.QUIZ_TYPE)
        self.assertEqual(d["limits"]["stories"], contract.MAX_STORIES)

    def test_prompt_has_checkboxes_and_both_sections(self):
        text = usage.prompt_text()
        self.assertIn("- [x]", text)
        self.assertIn("- [ ]", text)
        self.assertIn("你负责（主模型）", text)
        self.assertIn("MCP 固定提供", text)
        self.assertIn("可调要求", text)
        self.assertIn("执行顺序", text)

    def test_resource_json_roundtrip(self):
        payload = json.loads(usage.resource_json())
        self.assertEqual(payload["version"], contract.VERSION)
        self.assertEqual(len(payload["checklist"]["adjustable"]),
                         len(usage.ADJUSTABLE))
        self.assertEqual(len(payload["checklist"]["fixed"]), len(usage.FIXED))

    def test_usage_guide_tool_envelope(self):
        result = usage_guide(scope="usage-tool")
        self.assertTrue(result["ok"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["data"]["scope"], "usage-tool")

    def test_prompt_and_resource_are_registered(self):
        prompts = asyncio.run(mcp.list_prompts())
        resources = asyncio.run(mcp.list_resources())
        self.assertIn("ppt_quiz_workflow", [p.name for p in prompts])
        self.assertIn("pptquiz://usage", [str(r.uri) for r in resources])


if __name__ == "__main__":
    unittest.main()
