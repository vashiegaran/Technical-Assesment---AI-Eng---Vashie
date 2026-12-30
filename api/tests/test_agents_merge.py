from pathlib import Path
import tempfile
import unittest

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.merge import merge_node
from api.agents.types import Claim, Finding, Task, ToolCallLog
from api.db import initialize_database
from api.llm.usage import UsageLedger
from api.tools.common import ToolContext
from api.tools.types import Source


class MergeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        database_path = Path(temporary.name) / "app.db"
        initialize_database(database_path)
        self.evidence = EvidenceStore()
        for key, article in (("c1", "a1"), ("c2", "a2"), ("c3", "a3")):
            self.evidence.add(Source(key=key, type="archive", chunk_id=key, article_id=article,
                                     title=key, text="evidence"))
        self.context = type("Context", (), {"evidence": self.evidence})()
        self.config = {"configurable": {"request_context": self.context}}

    def claim(self, identifier, text, kind, keys, task_id="t1"):
        return Claim(id=identifier, text=text, claim_type=kind, task_id=task_id, found_by="document", source_keys=keys)

    def finding(self, task_id, claims, met=True, gap=None):
        return Finding(task_id=task_id, agent="document", claims=claims,
                       checklist=[], gaps=[gap] if gap else [], tool_calls=[])

    def test_deduplicates_claims_merges_sources_and_calculates_strength(self):
        first = self.claim("old1", "Nvidia partnered with YTL", "fact", ["c1"])
        duplicate = self.claim("old2", "NVIDIA partnered with YTL", "causal", ["c2"])
        state = {"plan": [Task(id="t1", question="q", kind="causal", agent="document", entities=[], checklist=[])],
                 "findings": [self.finding("t1", [first]), self.finding("t1", [duplicate])], "challenges": []}
        result = merge_node(state, self.config)
        self.assertEqual(len(result["claims"]), 1)
        self.assertEqual(result["claims"][0].id, "k1")
        self.assertEqual(result["claims"][0].claim_type, "causal")
        self.assertEqual(result["claims"][0].source_keys, ["c1", "c2"])
        self.assertEqual(result["claims"][0].strength, "multi_source")

    def test_stable_ids_gaps_and_skeptic_priority(self):
        claims = [self.claim("x", "Fact", "fact", ["c1"]),
                  self.claim("y", "Causal claim", "causal", ["c2"]),
                  self.claim("z", "Relationship claim", "relationship", ["c3"])]
        state = {"plan": [], "findings": [self.finding("t1", claims, gap="missing")], "challenges": []}
        result = merge_node(state, self.config)
        self.assertEqual([claim.id for claim in result["claims"]], ["k1", "k2", "k3"])
        first_target = next(claim for claim in result["claims"] if claim.id == result["skeptic_targets"][0])
        self.assertEqual(first_target.claim_type, "causal")
        self.assertEqual(result["gaps"], ["missing"])

    def test_skeptic_skips_timeline_events_and_prefers_causal_task_claims(self):
        event = self.claim("e", "2021-12-02: Bridge opened a campus", "event", ["c1"], task_id="t1")
        other = self.claim("o", "AWS invests RM29 billion", "fact", ["c2"], task_id="t2")
        approvals = self.claim("a", "MIDA approved 12 data centre projects", "fact", ["c3"], task_id="t3")
        plan = [Task(id="t3", question="q", kind="causal", agent="document", entities=[], checklist=[])]
        state = {"plan": plan, "findings": [self.finding("t1", [event]), self.finding("t2", [other]),
                                           self.finding("t3", [approvals])], "challenges": []}
        result = merge_node(state, self.config)
        by_id = {claim.id: claim for claim in result["claims"]}
        targets = [by_id[target].text for target in result["skeptic_targets"]]
        self.assertNotIn("2021-12-02: Bridge opened a campus", targets)
        self.assertEqual(targets[0], "MIDA approved 12 data centre projects")


if __name__ == "__main__":
    unittest.main()