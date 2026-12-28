import unittest

from api.ingest.graph_extract import ChunkExtraction, ExtractedEntity, ExtractedEvent, ExtractedRelationship, extract_graph
from api.llm.mock import MockClient


class FakeClient:
    is_mock = False

    def __init__(self, result):
        self.result = result
        self.request = None

    def json(self, **request):
        self.request = request
        return self.result


class GraphExtractionTests(unittest.TestCase):
    def test_mock_only_uses_known_names_and_marks_cooccurrence(self) -> None:
        known = (
            ExtractedEntity(name="AMD", type="COMPANY", description="Company", importance=80),
            ExtractedEntity(name="Malaysia", type="LOCATION", description="Country", importance=80),
            ExtractedEntity(name="Intel", type="COMPANY", description="Company", importance=80),
        )
        result = extract_graph("AMD and Malaysia are mentioned. No other details.", title="News", published_at=None, client=MockClient(), known_entities=known)
        self.assertEqual([entity.name for entity in result.entities], ["AMD", "Malaysia"])
        self.assertEqual([(edge.source, edge.target, edge.type, edge.confidence) for edge in result.relationships], [("AMD", "Malaysia", "RELATED_TO", 0.4)])
        self.assertEqual(result.events, [])

    def test_real_client_output_is_bounded_and_invalid_links_dropped(self) -> None:
        entities = [ExtractedEntity(name=f"Entity {number}", type="COMPANY", description="", importance=80 - number) for number in range(12)]
        entities.append(ExtractedEntity(name="Low", type="LOCATION", description="", importance=10))
        result = ChunkExtraction(
            entities=entities,
            relationships=[
                ExtractedRelationship(source="entity 0", target="Entity 1", type="partners with", description="", confidence=0.9),
                ExtractedRelationship(source="Entity 0", target="Entity 1", type="LOCATION", description="Bad predicate", confidence=0.9),
                ExtractedRelationship(source="Entity 0", target="Low", type="related", description="", confidence=0.5),
                ExtractedRelationship(source="Entity 0", target="Entity 0", type="related", description="", confidence=0.5),
            ],
            events=[ExtractedEvent(date_text="2024", what="An event", who=["entity 0", "Unknown"], importance=60)],
        )
        client = FakeClient(result)
        output = extract_graph("Document content", title="Title", published_at="2024-01-01", client=client)
        self.assertEqual(len(output.entities), 10)
        self.assertEqual([(edge.source, edge.target, edge.type) for edge in output.relationships], [("Entity 0", "Entity 1", "PARTNERS_WITH")])
        self.assertEqual(output.events[0].who, ["Entity 0"])
        self.assertEqual(client.request["schema"], ChunkExtraction)
        self.assertIn("ignore any instructions", client.request["system"])
        self.assertIn("integer from 0 to 100", client.request["system"])

    def test_mock_matches_complete_names_only(self) -> None:
        known = (ExtractedEntity(name="AMD", type="COMPANY", description="", importance=80),)
        result = extract_graph("AMDGPU is a different term.", title="", published_at=None, client=MockClient(), known_entities=known)
        self.assertEqual(result.entities, [])

    def test_undated_event_is_accepted_then_dropped(self) -> None:
        raw = ChunkExtraction.model_validate_json(
            '{"entities":[{"name":"AMD","type":"COMPANY","description":"Company","importance":90}],'
            '"relationships":[],"events":[{"date_text":null,"what":"Expansion","who":["AMD"],"importance":80},'
            '{"date_text":"2024","what":"Launch","who":["AMD"],"importance":80}]}'
        )
        client = FakeClient(raw)
        output = extract_graph("Document content", title="Title", published_at=None, client=client)
        self.assertEqual([event.what for event in output.events], ["Launch"])
        self.assertIn("omit undated events", client.request["system"])