import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from houdini_agent.utils.memory_store import EpisodicRecord, MemoryStore, SemanticRecord
from houdini_agent.utils.reflection import ReflectionModule
from tests.test_team_memory import FakeEmbedder


class FakeAIClient:
    def __init__(self, payload):
        self.payload = payload

    def chat_stream(self, **_kwargs):
        yield {"type": "content", "content": json.dumps(self.payload)}


class SemanticMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.store = MemoryStore(
            db_path=Path(self.temp_dir.name) / "agent_memory.db",
            embedder=FakeEmbedder(),
        )

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_model_facing_searches_exclude_trial_rules(self):
        active = SemanticRecord(
            rule="Check active node paths before cooking",
            confidence=0.9,
            abstraction_level=0,
            status="active",
        )
        trial = SemanticRecord(
            rule="Check trial node paths before cooking",
            confidence=0.9,
            abstraction_level=0,
            status="trial",
        )
        self.store.add_semantic(active)
        self.store.add_semantic(trial)

        searches = (
            self.store.get_core_memories(max_count=10),
            [record for record, _score in self.store.search_semantic("node paths", top_k=10)],
            [record for record, _score in self.store.search_by_level("node paths", level=0, top_k=10)],
            [record for record, _score in self.store.search_all_levels("node paths", top_k=10)],
        )

        for records in searches:
            with self.subTest(records=records):
                self.assertEqual([record.id for record in records], [active.id])

    def test_manual_lifecycle_transitions_are_strict_and_atomic(self):
        approved = SemanticRecord(
            rule="Validate approved node paths before cooking",
            confidence=0.9,
            status="trial",
        )
        deprecated = SemanticRecord(
            rule="Validate obsolete node paths before cooking",
            confidence=0.9,
            status="trial",
        )
        self.store.add_semantic(approved)
        self.store.add_semantic(deprecated)

        self.assertTrue(self.store.transition_semantic_status(approved.id, "active"))
        self.assertTrue(self.store.transition_semantic_status(deprecated.id, "deprecated"))

        approved_saved = self.store.get_semantic(approved.id)
        deprecated_saved = self.store.get_semantic(deprecated.id)
        self.assertEqual(approved_saved.status, "active")
        self.assertGreater(approved_saved.validated_at, 0)
        self.assertEqual(deprecated_saved.status, "deprecated")
        self.assertEqual(deprecated_saved.validated_at, 0)
        self.assertEqual(
            [record.id for record, _score in self.store.search_semantic("node paths", top_k=10)],
            [approved.id],
        )

        self.assertFalse(self.store.transition_semantic_status(approved.id, "deprecated"))
        self.assertFalse(self.store.transition_semantic_status(deprecated.id, "active"))
        self.assertFalse(self.store.transition_semantic_status("missing", "active"))
        self.assertFalse(self.store.transition_semantic_status(approved.id, "unknown"))

    def test_upsert_duplicate_merges_sources_without_claiming_usage(self):
        first = self.store.upsert_semantic(
            SemanticRecord(
                rule="Validate the node path before cooking",
                source_episodes=["episode-1"],
                confidence=0.6,
                category="debug",
            ),
            confidence_increment=0.1,
        )
        second = self.store.upsert_semantic(
            SemanticRecord(
                rule="Validate the node path before cooking",
                source_episodes=["episode-2", "episode-1"],
                confidence=0.8,
                category="debug",
            ),
            confidence_increment=0.1,
        )

        self.assertEqual(first.outcome, "created")
        self.assertEqual(second.outcome, "merged")
        assert first.record is not None and second.record is not None
        saved = self.store.get_semantic(first.record.id)
        self.assertEqual(second.record.id, first.record.id)
        self.assertEqual(self.store.count_semantic(), 1)
        self.assertEqual(saved.source_episodes, ["episode-1", "episode-2"])
        self.assertAlmostEqual(saved.confidence, 0.6)
        self.assertEqual(saved.activation_count, 0)

    def test_light_sleep_links_rules_to_summary_episodes(self):
        reflection = ReflectionModule(store=self.store)
        client = FakeAIClient({
            "episodic_summary": "Validated the node before cooking.",
            "semantic_rules": [{
                "rule": "Validate the node path before cooking",
                "category": "debug",
                "abstraction_level": 2,
                "confidence": 0.7,
            }],
            "key_facts": [],
        })
        messages = [{"role": "user", "content": "Validate then cook"}]

        first = reflection.light_sleep("session-1", messages, client, "model", "provider")
        second = reflection.light_sleep("session-1", messages, client, "model", "provider")

        self.assertEqual(first["new_rules"], ["Validate the node path before cooking"])
        self.assertEqual(second["new_rules"], [])

        saved = self.store.get_all_semantic()[0]
        self.assertEqual(self.store.count_semantic(), 1)
        self.assertEqual(saved.source_episodes, [first["episodic_id"], second["episodic_id"]])
        self.assertEqual(saved.activation_count, 0)

    def test_deep_sleep_links_rules_and_key_facts_to_summary_episode(self):
        reflection = ReflectionModule(store=self.store)
        client = FakeAIClient({
            "episodic_summary": "Captured the complete workflow.",
            "semantic_rules": [{
                "rule": "Validate the node path before cooking",
                "category": "debug",
                "abstraction_level": 2,
                "confidence": 0.8,
            }],
            "procedural_strategies": [],
            "key_facts": ["用户始终使用中文回复"],
        })

        result = reflection.deep_sleep(
            "session-1",
            [{"role": "user", "content": "Capture this workflow"}],
            client,
            "model",
            "provider",
        )

        records = self.store.get_all_semantic()
        self.assertEqual(len(records), 2)
        self.assertTrue(all(
            record.source_episodes == [result["episodic_id"]]
            for record in records
        ))

    def test_task_reflection_merges_new_episode_sources(self):
        reflection = ReflectionModule(store=self.store)
        first_episode = EpisodicRecord(id="episode-1")
        second_episode = EpisodicRecord(id="episode-2")
        self.store.add_episodic(first_episode)
        self.store.add_episodic(second_episode)
        response = json.dumps({
            "semantic_rules": [{
                "rule": "Validate the node path before cooking",
                "category": "debug",
                "abstraction_level": 2,
                "confidence": 0.7,
            }],
            "strategy_updates": [],
            "skill_confidence": {},
        })

        with mock.patch.object(reflection, "store", wraps=self.store) as caller_store:
            rejected = reflection._parse_reflection_response(response, [])
            created = reflection._parse_reflection_response(response, [first_episode])
            merged = reflection._parse_reflection_response(response, [second_episode])
            caller_store.get_semantic.assert_not_called()
        self.assertEqual(rejected["new_rules"], [])
        self.assertEqual(created["new_rules"], ["Validate the node path before cooking"])
        self.assertEqual(merged["new_rules"], [])

        saved = self.store.get_all_semantic()[0]
        self.assertEqual(self.store.count_semantic(), 1)
        self.assertEqual(saved.source_episodes, ["episode-1", "episode-2"])
        self.assertEqual(saved.activation_count, 0)

    def test_rule_reflect_does_not_write_before_episode_is_inserted(self):
        reflection = ReflectionModule(store=self.store)
        episode = EpisodicRecord(success=False, retry_count=3)

        with mock.patch.object(self.store, "update_episodic_tags") as update_tags:
            reflected = reflection.rule_reflect(
                episode,
                [{"name": "cook", "success": False, "error": "failed"}],
            )

        self.assertIn("retry_heavy", reflected.tags)
        update_tags.assert_not_called()


if __name__ == "__main__":
    unittest.main()