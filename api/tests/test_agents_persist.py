import json
from pathlib import Path
import tempfile
import unittest
from threading import Event

from api.agents.context import RequestContext
from api.agents.evidence import EvidenceStore
from api.agents.nodes.persist import create_conversation_and_user_message, save_error_message, save_node, update_user_summary
from api.agents.types import Claim
from api.db import initialize_database, read_connection
from api.llm.usage import UsageLedger
from api.tests.agent_fixtures import FakeModels
from api.tools.common import ToolContext
from api.tools.types import Source


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database_path = Path(self.temporary.name) / "app.db"
        initialize_database(self.database_path)
        self.context = RequestContext("r1", "conv", 9999999999, Event(), lambda *_: None,
            ToolContext(self.database_path, None, {}, __import__("datetime").date(2026, 12, 28), FakeModels()),
            EvidenceStore(), object(), UsageLedger())
        self.config = {"configurable": {"request_context": self.context}}

    def test_conversation_creation_and_user_summary_update(self):
        conversation_id, user_id = create_conversation_and_user_message(self.database_path, "question long enough")
        update_user_summary(self.database_path, user_id, "standalone question")
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            rows = connection.execute("SELECT role,summary FROM messages WHERE conversation_id=?", (conversation_id,)).fetchall()
        self.assertEqual([(row["role"], row["summary"]) for row in rows], [("user", "standalone question")])
        with self.assertRaises(LookupError):
            create_conversation_and_user_message(self.database_path, "x", "missing")

    def test_save_metadata_strips_reasoning_recursively(self):
        conversation_id, user_id = create_conversation_and_user_message(self.database_path, "question")
        self.context.conversation_id = conversation_id
        source = Source(key="c1", type="archive", chunk_id="c1", article_id="a1", title="Nvidia", text="Nvidia GPU text", n=1)
        claim = Claim(id="k1", text="Nvidia makes GPUs", claim_type="fact", task_id="s1", found_by="document",
                      source_keys=["c1"])
        save_node({"question": "question", "answer": "Answer [1]", "answer_summary": "Answer",
                   "route": "simple", "sources": [source], "claims": [claim],
                   "nested": {"reasoning": "private"}}, self.config)
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            rows = connection.execute("SELECT role,metadata FROM messages WHERE conversation_id=? ORDER BY rowid",
                                      (conversation_id,)).fetchall()
        self.assertEqual([row["role"] for row in rows], ["user", "assistant"])
        metadata = json.loads(rows[1]["metadata"])
        self.assertNotIn("reasoning", json.dumps(metadata))

    def test_error_message_stores_error_metadata(self):
        conversation_id, _ = create_conversation_and_user_message(self.database_path, "question")
        message_id = save_error_message(self.database_path, conversation_id, None, "cancelled")
        with read_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            row = connection.execute("SELECT content,metadata FROM messages WHERE id=?", (message_id,)).fetchone()
        self.assertIn("Sorry", row["content"])
        self.assertEqual(json.loads(row["metadata"])["error"], "cancelled")


if __name__ == "__main__":
    unittest.main()