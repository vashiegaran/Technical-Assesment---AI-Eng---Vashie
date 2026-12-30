from datetime import date
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.verify import verify_node
from api.agents.types import Claim
from api.db import initialize_database
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeLLM, FakeModels
from api.tools.common import ToolContext
from api.tools.types import Source


class VerifyNodeTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.client = FakeLLM()
        self.context = RequestContext("r1", "c1", 9999999999, Event(),
            lambda event, data: self.events.append((event, data)),
            ToolContext(Path("app.db"), None, {}, date(2026, 12, 28), FakeModels()),
            EvidenceStore(), self.client, UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_supported_citations_and_invalid_citation_numbers(self):
        source = Source(key="c1", type="archive", chunk_id="c1", article_id="a1", title="Nvidia",
                        text="Nvidia makes GPU products for data centers.", n=1)
        state = {"answer": "Nvidia makes GPU products for data centers [1]. Also Nvidia makes GPUs [3].",
                 "sources": [source], "entities": ["Nvidia"], "claims": []}
        result = verify_node(state, self.config)["verification"]
        self.assertEqual(result.invalid_citations, [3])
        self.assertGreaterEqual(result.faithfulness, 0.5)
        self.assertTrue(any(name == "verification" for name, _ in self.events))

    def test_uncited_claim_and_mock_partial_do_not_call_llm(self):
        source = Source(key="c1", type="archive", chunk_id="c1", article_id="a1", title="Nvidia",
                        text="Nvidia makes products.", n=1)
        state = {"answer": "Nvidia makes products [1]. AMD has a market share of 44 percent.",
                 "sources": [source], "entities": ["Nvidia", "AMD"], "claims": []}
        result = verify_node(state, self.config)["verification"]
        self.assertTrue(any(item.startswith("uncited:") for item in result.unsupported_claims))
        self.assertEqual(self.client.calls, [])

    def test_cited_entity_missing_from_source_is_reported(self):
        source = Source(key="c1", type="archive", chunk_id="c1", article_id="a1", title="Microsoft investment",
                        text="Microsoft announced a RM10.5 billion cloud and AI investment.", n=1)
        state = {"answer": "Microsoft named MIDA as the agency [1].", "sources": [source],
                 "entities": ["Microsoft", "MIDA"], "claims": []}
        result = verify_node(state, self.config)["verification"]
        self.assertTrue(any("does not mention MIDA" in item for item in result.unsupported_claims))

    def test_no_claims_has_faithfulness_one(self):
        result = verify_node({"answer": "No data available.", "sources": [], "entities": [], "claims": []},
                             self.config)["verification"]
        self.assertEqual(result.faithfulness, 1.0)
        self.assertEqual(result.checked_claims, 0)


if __name__ == "__main__":
    unittest.main()