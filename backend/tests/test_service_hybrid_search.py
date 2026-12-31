import unittest
from types import SimpleNamespace
from unittest.mock import patch

from upstash_vector.types import FusionAlgorithm, QueryMode, WeightingStrategy

from app.voice.catalog import search_services


class HybridServiceSearchTests(unittest.TestCase):
    def test_uses_upstash_native_hybrid_query(self):
        hit = SimpleNamespace(
            id="S003",
            score=0.99,
            metadata={
                "service_id": "S003",
                "name": "Fade Haircut",
                "category": "Hair",
                "gender": "Male",
                "price_inr": 550,
                "duration_min": 45,
            },
        )

        class FakeIndex:
            def query(self, **kwargs):
                self.kwargs = kwargs
                return [hit]

        index = FakeIndex()
        with patch("app.voice.catalog.get_vector_index", return_value=index):
            results = search_services("modern haircut", "Male")

        self.assertEqual(results[0]["service_id"], "S003")
        self.assertEqual(index.kwargs["data"], "modern haircut")
        self.assertIs(index.kwargs["query_mode"], QueryMode.HYBRID)
        self.assertIs(index.kwargs["weighting_strategy"], WeightingStrategy.IDF)
        self.assertIs(index.kwargs["fusion_algorithm"], FusionAlgorithm.RRF)
        self.assertIn("Male", index.kwargs["filter"])
        self.assertIn("Unisex", index.kwargs["filter"])

    def test_rechecks_gender_against_catalog_metadata(self):
        hit = SimpleNamespace(
            id="S001",
            score=0.99,
            metadata={
                "service_id": "S001",
                "name": "Classic Men's Haircut",
                "gender": "Male",
            },
        )

        class FakeIndex:
            def query(self, **_kwargs):
                return [hit]

        with patch("app.voice.catalog.get_vector_index", return_value=FakeIndex()):
            results = search_services("men haircut", "Female")

        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
