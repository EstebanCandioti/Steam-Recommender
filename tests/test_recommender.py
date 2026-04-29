import time
import unittest
from unittest import mock

import recommender


class RecommenderSmokeTests(unittest.TestCase):
    def test_achievement_ratio_softly_boosts_profile_weight(self):
        now = int(time.time())
        games = [
            {
                "appid": 1,
                "name": "Boosted RPG",
                "playtime_hours": 10,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["RPG"],
                "genres": ["RPG"],
                "achievement_ratio": 1.0,
            },
            {
                "appid": 2,
                "name": "Plain Action",
                "playtime_hours": 10,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Action"],
                "genres": ["Action"],
            },
        ]

        profile = recommender.build_user_profile_with_decay(games, half_life_months=12.0)

        self.assertAlmostEqual(profile["RPG"], 1.0, places=3)
        self.assertGreater(profile["RPG"], profile["Action"])
        self.assertAlmostEqual(profile["Action"], 1 / (1 + recommender.ACHIEVEMENT_BOOST_K), places=3)

    def test_retomar_recommendation_prefers_matching_rated_game(self):
        now = int(time.time())
        owned_games = [
            {
                "appid": 10,
                "name": "Puzzle Master",
                "playtime_hours": 12,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Puzzle", "Mystery", "Detective"],
                "genres": ["Puzzle"],
                "metacritic": 88,
            },
            {
                "appid": 20,
                "name": "Puzzle Candidate",
                "playtime_hours": 1.2,
                "playtime_2weeks_hours": 0,
                "last_played": now - 7 * 86400,
                "tags": ["Puzzle", "Mystery", "Detective"],
                "genres": ["Puzzle"],
                "metacritic": 80,
            },
            {
                "appid": 30,
                "name": "Shooter Candidate",
                "playtime_hours": 1.0,
                "playtime_2weeks_hours": 0,
                "last_played": now - 7 * 86400,
                "tags": ["Shooter", "Action"],
                "genres": ["Action"],
                "metacritic": 80,
            },
        ]
        ratings = {
            "10": {"rating": 5, "comment": ""},
        }

        with mock.patch("recommender.load_feedback_profile", return_value={"tag_adjustments": {}, "game_signals": {}, "version": 1}):
            resp = recommender.recommend(
                owned_games,
                [],
                ratings,
                mode="retomar",
                n=5,
                half_life_months=12.0,
            )

        self.assertIn("results", resp)
        self.assertGreaterEqual(len(resp["results"]), 2)
        top = resp["results"][0]
        self.assertEqual(top["appid"], 20)
        self.assertTrue(top["score"] >= resp["results"][1]["score"])
        self.assertIn("top_matching_tags", top["score_breakdown"])
        self.assertEqual(top["score_breakdown"]["similar_rated_game"]["name"], "Puzzle Master")
        self.assertIn("Puzzle", top["score_breakdown"]["top_matching_tags"])

    def test_comprar_penalizes_suppressed_tags(self):
        now = int(time.time())
        owned_games = [
            {
                "appid": 100,
                "name": "Strategy Core",
                "playtime_hours": 20,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Strategy", "Tactics", "Logistics"],
                "genres": ["Strategy"],
                "metacritic": 85,
            },
            {
                "appid": 101,
                "name": "Magic Reject",
                "playtime_hours": 1.0,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Magic"],
                "genres": ["RPG"],
                "metacritic": 70,
            },
        ]
        ratings = {
            "100": {"rating": 5, "comment": ""},
            "101": {"rating": 1, "comment": ""},
        }
        store_catalog = [
            {
                "appid": 201,
                "name": "Suppressed Candidate",
                "tags": ["Strategy", "Tactics", "Magic"],
                "genres": ["Strategy"],
                "metacritic": 82,
                "recommendations": 10000,
                "discount_pct": 0,
                "is_free": False,
            },
            {
                "appid": 202,
                "name": "Control Candidate",
                "tags": ["Strategy", "Tactics", "Logistics"],
                "genres": ["Strategy"],
                "metacritic": 82,
                "recommendations": 10000,
                "discount_pct": 0,
                "is_free": False,
            },
        ]

        with mock.patch(
            "recommender.load_feedback_profile",
            return_value={"tag_adjustments": {"Magic": -1.0}, "game_signals": {}, "version": 1},
        ):
            resp = recommender.recommend(
                owned_games,
                store_catalog,
                ratings,
                mode="comprar",
                n=10,
                half_life_months=12.0,
            )

        by_appid = {item["appid"]: item for item in resp["results"]}
        self.assertIn(201, by_appid)
        self.assertIn(202, by_appid)
        self.assertTrue(by_appid[201]["score_breakdown"]["suppressed_tag_penalty"])
        self.assertFalse(by_appid[202]["score_breakdown"]["suppressed_tag_penalty"])
        self.assertLess(by_appid[201]["score_raw"], by_appid[202]["score_raw"])

    def test_comprar_penalizes_games_similar_to_ignored_titles(self):
        now = int(time.time())
        owned_games = [
            {
                "appid": 300,
                "name": "Tactics Favorite",
                "playtime_hours": 18,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Strategy", "Tactics", "Planning"],
                "genres": ["Strategy"],
                "metacritic": 86,
            },
            {
                "appid": 3010,
                "name": "Ops Favorite",
                "playtime_hours": 18,
                "playtime_2weeks_hours": 0,
                "last_played": now,
                "tags": ["Command", "Logistics", "Operations"],
                "genres": ["Strategy"],
                "metacritic": 84,
            },
        ]
        ratings = {
            "300": {"rating": 5, "comment": ""},
            "3010": {"rating": 5, "comment": ""},
        }
        store_catalog = [
            {
                "appid": 900,
                "name": "Ignored Template",
                "tags": ["Strategy", "Tactics", "Planning"],
                "genres": ["Strategy"],
                "metacritic": 75,
                "recommendations": 9000,
                "discount_pct": 0,
                "is_free": False,
            },
            {
                "appid": 301,
                "name": "Too Similar To Ignored",
                "tags": ["Strategy", "Tactics", "Planning"],
                "genres": ["Strategy"],
                "metacritic": 82,
                "recommendations": 12000,
                "discount_pct": 0,
                "is_free": False,
            },
            {
                "appid": 302,
                "name": "Control Purchase",
                "tags": ["Command", "Logistics", "Operations"],
                "genres": ["Strategy"],
                "metacritic": 82,
                "recommendations": 12000,
                "discount_pct": 0,
                "is_free": False,
            },
        ]

        with mock.patch("recommender.load_feedback_profile", return_value={"tag_adjustments": {}, "game_signals": {}, "version": 1}):
            resp = recommender.recommend(
                owned_games,
                store_catalog,
                ratings,
                mode="comprar",
                n=10,
                not_interested_ids={900},
                half_life_months=12.0,
            )

        by_appid = {item["appid"]: item for item in resp["results"]}
        self.assertIn(301, by_appid)
        self.assertIn(302, by_appid)
        self.assertGreater(by_appid[301]["score_breakdown"]["ignored"]["raw"], 0)
        self.assertEqual(by_appid[302]["score_breakdown"]["ignored"]["raw"], 0)
        self.assertLess(by_appid[301]["score_raw"], by_appid[302]["score_raw"])


if __name__ == "__main__":
    unittest.main()
