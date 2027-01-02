import unittest
from types import SimpleNamespace
from unittest.mock import patch

from upstash_vector.types import FusionAlgorithm, QueryMode, WeightingStrategy

from app.voice.catalog import find_services, infer_service_gender, search_services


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

    def test_unknown_gender_does_not_search(self):
        with patch("app.voice.catalog.search_services") as search:
            result = find_services(
                {},
                queries=["hair color", "eyebrow"],
            )

        search.assert_not_called()
        self.assertIn("Gender is required", result)

    def test_female_gender_is_inferred_but_must_be_confirmed(self):
        session = {}
        with patch("app.voice.catalog.search_services") as search:
            result = find_services(
                session,
                queries=["nail art", "upper lip"],
            )

        search.assert_not_called()
        self.assertEqual(session["pending_gender"], "Female")
        self.assertIn("women", result.lower())
        self.assertNotIn("gender", session)

    def test_inferred_gender_searches_only_after_confirmation(self):
        session = {
            "categories": ["nail art", "upper lip"],
            "pending_gender": "Female",
        }
        with patch(
            "app.voice.catalog.search_services",
            return_value=[],
        ) as search:
            result = find_services(
                session,
                gender_confirmed=True,
            )

        self.assertEqual(search.call_count, 2)
        search.assert_called_with("upper lip", "Female")
        self.assertEqual(session["gender"], "Female")
        self.assertIn("nail art", result)

    def test_combined_gender_specific_query_is_inferred(self):
        self.assertEqual(
            infer_service_gender(["nail art and upper lip"]),
            "Female",
        )

    def test_generic_hair_color_does_not_cancel_female_upper_lip_signal(self):
        self.assertEqual(
            infer_service_gender(["hair color", "eyebrow", "upper lip threading"]),
            "Female",
        )

    def test_beard_signal_resolves_generic_hair_color_to_male(self):
        self.assertEqual(
            infer_service_gender(["hair color", "beard trim"]),
            "Male",
        )

    def test_gender_question_is_direct_confirmation(self):
        with patch("app.voice.catalog.search_services") as search:
            result = find_services(
                {},
                queries=["hair color", "beard trim"],
            )

        search.assert_not_called()
        self.assertIn("Are you looking for services for men?", result)


if __name__ == "__main__":
    unittest.main()
