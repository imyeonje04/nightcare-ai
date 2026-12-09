import csv
from datetime import datetime
import json
from io import BytesIO
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from shapely.geometry import Point

import networkx as nx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ai import AIUnavailable, LocalAI
from catalog import TO_LONLAT, WEB_DATA, research_grids, research_statistics
from chat import reply
from configure_keys import save as save_settings
from geocode import AddressSearch, AddressSearchError
from search import Search, engine_module, holidays_in, parse_time
from server import create_app
from user_profile import apply_profile, role_context


class NightCareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.search = Search()
        cls.origin = cls.search.map["demo"]["태평1동"]
        cls.conditions = {"origin": cls.origin, "departure": "2026-12-03T14:00", "purpose": "pharmacy"}

    def facility(self, name):
        return next(f for f in self.search.facilities if f["name"] == name)

    def recommendations(self, **conditions):
        return self.search.recommendations({**self.conditions, **conditions})

    def route_to(self, name, **conditions):
        result = self.search.recommendations({**self.conditions, **conditions}, self.facility(name)["id"])
        return result["items"][0]

    def test_facilities_and_map(self):
        facilities = self.search.facilities
        self.assertEqual(Counter(f["type"] for f in facilities), {"pharmacy": 144, "other": 4, "night": 4, "store": 191})
        self.assertEqual(len({f["id"] for f in facilities}), 343)
        self.assertEqual(sum(f["coordinate_review"] for f in facilities), 11)
        self.assertEqual(len(self.search.map["demo"]), 5)
        self.assertEqual(len(self.search.map["districts"]), 5)
        self.assertEqual(len(self.search.map["roads"]), 5753)
        self.assertGreater(self.search.stats["metric_road_km"], 0)

    def test_csv_store_registry_updates_pins_and_routes(self):
        stats = self.search.stats["store_registry"]
        self.assertEqual(stats["listed"], self.search.stats["counts"]["store"] + stats["unlocated"]
                         + stats["duplicate"] + stats["excluded_after_review"])
        self.assertTrue(any(f["name"] == "씨유 태평본점" and "수정로88번길 6" in f["address"]
                            for f in self.search.facilities))
        self.assertFalse(any("이마트24R태평본점" in f["name"] for f in self.search.facilities))
        self.assertTrue(all(f["reference"] and "행정안전부" in f["source"]
                            for f in self.search.facilities if f["type"] == "store"))
        store = self.facility("지에스(GS)25 수정중앙점")
        self.assertAlmostEqual(store["lat"], 37.444200, places=5)
        self.assertAlmostEqual(store["lon"], 127.134987, places=5)
        result = self.search.recommendations(
            {**self.conditions, "purpose": "store", "medicine": "타이레놀정 500mg", "purchaser_age": 30}, store["id"]
        )
        route = result["items"][0]["route"]
        self.assertEqual(route["trace"][-1], [store["x"], store["y"]])

    def test_map_review_excludes_closed_stores_and_labels_pending_registration(self):
        stats = self.search.stats["store_registry"]
        self.assertEqual(stats["excluded_after_review"], 22)
        self.assertEqual(stats["registration_pending"], 5)
        self.assertFalse(any("남문로6번길 1 (" in f["address"] and f["type"] == "store"
                             for f in self.search.facilities))
        self.assertFalse(self.facility("세븐일레븐 성남태평점")["registration_pending"])
        store = self.facility("세븐일레븐 성남복정하나점")
        self.assertIn("복정로158번길 5", store["address"])
        self.assertTrue(store["registration_pending"])
        conditions = {**self.conditions, "purpose": "store", "medicine": "타이레놀정 500mg", "purchaser_age": 30}
        self.assertEqual(self.search.recommendations(conditions, store["id"])["items"], [])

    def test_cloud_web_entry_point_uses_the_same_data_and_api(self):
        with patch.dict("os.environ", {"NIGHTCARE_PUBLIC_AI": "0"}):
            client = create_app().test_client()
        with client.get("/") as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get("/api/health").json["facilities"], 343)
        self.assertEqual(client.get("/api/config").json["chat"], "rules")
        with patch("search.datetime", wraps=datetime) as clock:
            clock.now.return_value = parse_time("2026-12-03T14:00")
            opening = client.get("/api/facilities/open")
        self.assertEqual(opening.status_code, 200)
        self.assertTrue(opening.json)
        for row in opening.json:
            self.assertNotEqual(self.search.by_id[row["id"]]["type"], "store")
            self.assertIn(row["status"], {"scheduled", "near"})
        self.assertEqual(len(client.get("/api/research/layers").json), 617)
        self.assertEqual(client.get("/.env").status_code, 404)
        result = client.post("/api/recommendations", json=self.conditions).json
        self.assertEqual(result["items"], json.loads(json.dumps(self.recommendations()["items"])))
        blocked = client.post("/api/geocode", json={"kind": "address", "query": "성남대로 1342"},
                              headers={"Origin": "https://example.com"})
        self.assertEqual(blocked.status_code, 403)

    def test_private_settings_are_reusable_by_address_and_chat(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            with patch("settings.SETTINGS_FILE", path), patch("configure_keys.SETTINGS_FILE", path), patch.dict("os.environ", {}, clear=True):
                geocoder = AddressSearch()
                self.assertFalse(geocoder.key)
                with self.assertRaises(AddressSearchError) as unavailable:
                    geocoder.find("성남대로 1342")
                self.assertEqual(unavailable.exception.status, 503)
                save_settings({"KAKAO_REST_API_KEY": "mock-kakao-key", "GROQ_API_KEY": "mock-groq-key",
                               "NIGHTCARE_AI_PROVIDER": "groq"})
                self.assertEqual(LocalAI().key, "mock-groq-key")
                document = {"road_address": {"address_name": "경기 성남시 수정구 성남대로 1342",
                                             "x": "127.13", "y": "37.45"}}
                with patch("geocode.urlopen", return_value=BytesIO(json.dumps({"documents": [document]}).encode())) as request:
                    point, = geocoder.find("성남대로 1342")
                self.assertEqual(request.call_args.args[0].get_header("Authorization"), "KakaoAK mock-kakao-key")
                self.assertEqual((point["lat"], point["lon"]), (37.45, 127.13))
                with patch.dict("os.environ", {"KAKAO_REST_API_KEY": "process-key"}):
                    self.assertEqual(geocoder.key, "process-key")

    def test_real_walk_and_profile_distances(self):
        items = [self.route_to("청년약국", route_profile=profile) for profile in ("fastest", "no_stairs", "comfortable")]
        fastest, no_stairs, comfortable = [item["route"] for item in items]
        self.assertEqual(fastest["distance"], 457.89)
        self.assertGreater(comfortable["distance"], fastest["distance"])
        self.assertNotEqual(comfortable["points"], fastest["points"])
        self.assertEqual(no_stairs["tagged_steps_m"], 0)
        self.assertGreater(len(fastest["points"]), 2)
        self.assertTrue(fastest["connectors"])
        for i, coordinate in enumerate(("x", "y")):
            self.assertAlmostEqual(fastest["trace"][0][i], self.origin[coordinate], delta=0.02)
            for item in items:
                self.assertAlmostEqual(item["route"]["trace"][-1][i], item["facility"][coordinate], delta=0.02)
        self.assertEqual(items[2]["minutes"], round(comfortable["distance"] / 1.2 / 60, 2))

    def test_dem_changes_comfortable_route_and_reports_missing_elevation(self):
        origin = self.search.map["demo"]["태평2동"]
        fastest = self.route_to("세린약국", origin=origin, route_profile="fastest")["route"]
        comfortable = self.route_to("세린약국", origin=origin, route_profile="comfortable")["route"]
        self.assertNotEqual(comfortable["points"], fastest["points"])
        self.assertGreater(comfortable["distance"], fastest["distance"])
        self.assertLess(comfortable["dem_ascent_m"], fastest["dem_ascent_m"])
        self.assertLess(comfortable["dem_descent_m"], fastest["dem_descent_m"])
        self.assertGreater(comfortable["dem_covered_m"], 0)
        self.assertEqual(comfortable["dem_uncovered_m"], 0)

        partial = self.route_to("청년약국", route_profile="comfortable")["route"]
        self.assertGreater(partial["dem_covered_m"], 0)
        self.assertGreater(partial["dem_uncovered_m"], 0)
        for _, _, edge in self.search.engine.g.edges(data=True):
            if edge["steps"] or edge["highway"] == "connector" or any(
                edge.get(tag) not in ("", None, "no", "0") for tag in ("bridge", "tunnel", "layer")
            ):
                self.assertIsNone(edge["elevation"])

    def test_chat_uses_selected_conditions_on_first_turn(self):
        selected = {"purpose": "symptoms", "symptoms": "발열", "patient": "본인", "mode": "walk",
                    "route_profile": "comfortable", "safety_status": "answered"}
        result = reply(self.search, {"state": selected, "message": "주의사항 알려줘", "prepare_only": True,
                                     "origin": self.origin})
        self.assertTrue(result["information_only"])
        self.assertEqual(result["medicine_info"]["intent_id"], "fever")
        self.assertEqual(result["state"]["route_profile"], "comfortable")
        self.assertEqual(result["state"]["patient"], "본인")

    def test_chat_recomputes_real_results_and_recalls_a_pharmacy(self):
        data = {"origin": self.origin, "prepare_only": True, "auto_search": True,
                "profile": {"userAgeGroup": "성인"}}
        selected = {"patient": "본인", "purchaser": "본인", "mode": "walk", "safety_status": "answered",
                    "departure": "2026-12-03T14:00"}
        first = reply(self.search, {**data, "state": selected, "message": "운영 중인 일반약국을 찾아줘."})
        self.assertTrue(first["recommendation_executed"])
        self.assertTrue(first["result"]["items"])
        self.assertEqual({item["facility"]["type"] for item in first["result"]["items"]}, {"pharmacy"})
        target = first["result"]["items"][0]["facility"]["id"]
        store = reply(self.search, {**data, "state": first["state"], "message": "편의점 중에서 두통약 살 곳 찾아줘."})
        self.assertEqual({item["facility"]["type"] for item in store["result"]["items"]}, {"store"})
        self.assertEqual(store["state"]["patient"], "본인")
        driving = reply(self.search, {**data, "state": store["state"], "message": "걸어가는 대신 차로 이동할게."})
        self.assertEqual(driving["conditions"]["mode"], "drive")
        self.assertTrue(all(item["route"] is None for item in driving["result"]["items"]))
        with patch("chat.parse_time", return_value=parse_time("2026-12-03T14:00")):
            later = reply(self.search, {**data, "state": driving["state"], "message": "출발시간을 30분 뒤로 바꿔줘."})
        self.assertEqual(later["result"]["departure"], "2026-12-03T14:30:00+09:00")
        clarification = reply(self.search, {**data, "state": later["state"], "previous_pharmacy_id": target,
                                           "message": "그 약국으로 가는 편한 길을 보여줘."})
        self.assertIn("도보 기준", clarification["conversation_question"])
        self.assertNotIn("result", clarification)
        walking = reply(self.search, {**data, "state": clarification["state"], "message": "걸어서 갈게."})
        self.assertEqual(walking["result"]["route_profile"], "comfortable")
        self.assertEqual([item["facility"]["id"] for item in walking["result"]["items"]], [target])
        self.assertGreater(walking["result"]["items"][0]["route"]["distance"], 0)

    def test_guided_chat_asks_for_patient_then_location_and_travel_mode(self):
        data = {"guided_chat": True, "prepare_only": True, "auto_search": True,
                "profile": {"userAgeGroup": "성인"}, "demo_departure": self.conditions["departure"]}
        initial = reply(self.search, {**data, "message": "약국 찾아줘"})
        self.assertEqual(initial["next_field"], "patient")
        symptom = reply(self.search, {**data, "message": "나 머리가 아파"},
                        extract=lambda _: {"patient": "본인"})
        self.assertEqual(symptom["next_field"], "patient")
        self.assertNotIn("patient", symptom["state"])
        no_profile = {**data, "profile": None}
        explicit = reply(self.search, {**no_profile, "message": "제가 먹을 두통약 살 곳을 찾아줘"})
        self.assertEqual(explicit["state"]["patient"], "본인")
        self.assertEqual(explicit["next_field"], "age")
        for answer, group in (("복용자 연령대는 성인이에요", "성인"), ("잘 모르겠어요", "잘 모르겠어요")):
            with self.subTest(age_group=group):
                aged = reply(self.search, {**no_profile, "state": explicit["state"], "message": answer})
                self.assertEqual(aged["state"]["age_group"], group)
                self.assertTrue(aged["need_location"])
        aged = reply(self.search, {**no_profile, "state": explicit["state"], "message": "30살이에요"})
        self.assertEqual(aged["state"]["age"], 30)
        self.assertNotIn("purchaser_age", aged["state"])
        self.assertTrue(aged["need_location"])
        patient = reply(self.search, {**data, "message": "가족이 먹을 약이에요", "state": initial["state"]})
        self.assertEqual(patient["state"]["patient"], "가족 또는 지인")
        self.assertTrue(patient["need_location"])
        located = reply(self.search, {**data, "origin": self.origin, "message": "이 위치로 찾아줘", "state": patient["state"]})
        self.assertEqual(located["next_field"], "mode")
        self.assertNotIn("mode", located["state"])
        self.assertNotIn("result", located)
        for message, mode in (("도보", "walk"), ("자동차", "drive")):
            with self.subTest(mode=mode):
                result = reply(self.search, {**data, "origin": self.origin, "message": message, "state": located["state"]})
                self.assertTrue(result["recommendation_executed"])
                self.assertEqual(result["conditions"]["mode"], mode)
                self.assertEqual(result["conditions"]["patient"], "가족 또는 지인")

    def test_citizen_search_hides_unverified_pharmacies_but_keeps_registered_headache_candidates(self):
        conditions = {**self.conditions, "departure": "2026-12-03T02:00", "available_only": True}
        self.assertEqual(self.search.recommendations(conditions)["items"], [])
        daytime = self.search.recommendations({**conditions, "departure": "2026-12-03T14:00"})
        self.assertTrue(daytime["items"])
        self.assertTrue(all(row["status"] in ("scheduled", "near") for row in daytime["items"]))
        chat = reply(self.search, {"message": "머리가 아파요", "origin": self.origin, "prepare_only": True})
        self.assertEqual(chat["state"]["intent_id"], "headache")
        result = self.search.recommendations({**chat["state"], **conditions, "purpose": chat["state"]["purpose"]})
        self.assertEqual(result["related_medicine_category"], "해열진통제")
        self.assertTrue(result["items"])
        self.assertTrue(all(row["status"] == "registration" for row in result["items"]))
        restricted = self.search.recommendations({**conditions, "purpose": "symptoms", "symptoms": "두통",
                                                   "purchaser_elementary": True})
        self.assertEqual(restricted["store_restriction"], "buyer")
        self.assertFalse(restricted["items"])

    def test_gps_without_demo_identifier(self):
        origin = {"lat": self.origin["lat"], "lon": self.origin["lon"]}
        result = self.route_to("청년약국", origin=origin)
        self.assertIsNotNone(result["route"])
        self.assertAlmostEqual(result["route"]["distance"], 457.89, delta=0.1)

    def test_step_free_profiles_can_join_nearby_ground_path(self):
        lon, lat = TO_LONLAT.transform(968050.6055, 1942301.1085)
        origin = {"lat": lat, "lon": lon}
        fastest = self.route_to("365열린큰약국", origin=origin)["route"]
        self.assertFalse(fastest.get("origin_approach_unverified"))
        for profile in ("no_stairs", "comfortable"):
            with self.subTest(profile=profile):
                item = self.route_to("365열린큰약국", origin=origin, route_profile=profile)
                self.assertIsNone(item["failure"])
                self.assertTrue(item["route"]["origin_approach_unverified"])
                self.assertEqual(item["route"]["tagged_steps_m"], 0)

    def test_slower_route_can_be_compared_after_closing(self):
        conditions = {"departure": "2026-12-09T22:23:38.200000+09:00"}
        fastest = self.route_to("청년약국", **conditions)
        slower = self.route_to("청년약국", route_profile="comfortable", **conditions)
        self.assertEqual(fastest["status"], "near")
        self.assertEqual(slower["status"], "outside")
        self.assertIsNotNone(slower["route"])
        strict = self.recommendations(route_profile="comfortable", available_only=True,
                                      facility_id=slower["facility"]["id"], **conditions)
        self.assertEqual(strict["items"], [])

    def test_gps_joins_middle_of_long_road_beyond_node_radius(self):
        point = Point(964147.4295, 1940664.285)
        nearest_node_distance, _ = self.search.engine.tree.query([point.x, point.y])
        self.assertGreater(nearest_node_distance, 75)
        lon, lat = TO_LONLAT.transform(point.x, point.y)
        item = self.route_to("13약국", origin={"lon": lon, "lat": lat})
        self.assertIsNone(item["failure"])
        self.assertGreater(item["minutes"], 0)
        self.assertIsNotNone(item["arrival"])
        self.assertGreater(len(item["route"]["points"]), 2)
        road_entry = item["route"]["points"][0]
        self.assertEqual(item["route"]["connectors"][0][1], road_entry)
        self.assertLess(point.distance(Point(road_entry)), 10)

    def test_route_failures_do_not_pretend_to_be_routes(self):
        self.assertEqual(self.recommendations(mode="drive")["failure"], "drive_unsupported")
        outside = self.recommendations(origin={"lat": 35, "lon": 129})
        self.assertEqual(outside["failure"], "origin_off_network")
        self.assertTrue(all(item["route"] is None and item["arrival"] is None for item in outside["items"]))
        outlier = self.route_to("제2판교약국")
        self.assertEqual(outlier["failure"], "coordinate_review")
        self.assertIsNone(outlier["route"])
        self.assertEqual(self.route_to("더편한365모란약국")["failure"], "disconnected")

    def test_day_night_and_holiday(self):
        day = self.recommendations()
        self.assertTrue(any(r["facility"]["type"] == "pharmacy" and r["status"] == "scheduled" for r in day["items"]))
        night = self.recommendations(departure="2026-12-03T22:30")
        self.assertEqual(night["items"][0]["facility"]["type"], "night")
        self.assertFalse(any(r["facility"]["type"] == "store" for r in night["items"]))
        holiday = self.route_to("청년약국", departure="2026-12-25T14:00")
        self.assertTrue(holiday["holiday"])
        self.assertEqual(holiday["status"], "unknown")
        self.assertEqual(self.route_to("청년약국", departure="2026-12-03T22:30")["status"], "outside")

    def test_midnight_end_and_conflict(self):
        midnight = self.route_to("성남참조은약국", departure="2026-12-04T00:20")
        self.assertEqual(midnight["status"], "scheduled")
        self.assertEqual(midnight["closes"], "2026-12-04T01:00:00+09:00")
        near = self.route_to("성남참조은약국", departure="2026-12-04T00:27")
        self.assertEqual(near["status"], "near")
        closed = self.route_to("성남참조은약국", departure="2026-12-04T01:00")
        self.assertNotIn(closed["status"], ("scheduled", "near"))
        conflict = self.route_to("산성메디칼약국", departure="2026-12-03T22:30")
        self.assertEqual(conflict["status"], "conflict")
        self.assertTrue(conflict["facility"]["schedule_conflict"])

    def test_actual_visitor_speed_and_both_input_channels(self):
        guided = self.recommendations(speed=0.7)
        chat = reply(self.search, {"origin": self.origin, "demo_departure": self.conditions["departure"],
                                   "message": "75세 어머니가 직접 걸어갈 약국을 찾아줘"})
        self.assertEqual(chat["state"]["age"], 75)
        self.assertEqual(chat["state"]["speed"], 0.7)
        self.assertEqual(chat["result"]["items"], guided["items"])
        next_turn = reply(self.search, {"state": chat["state"], "prepare_only": True, "message": "제가 대신 걸어갈게요"})
        self.assertEqual(next_turn["state"]["age"], 75)
        self.assertEqual(next_turn["state"]["speed"], 1.2)
        self.assertEqual(next_turn["state"]["origin"], self.origin)

    def test_profile_resolves_roles_and_route_time_without_gender_weight(self):
        adult = {"userAgeGroup": "성인", "userGender": "남성"}
        older = {"userAgeGroup": "65세 이상 고령자", "userGender": "남성"}
        conditions = {"patient": "어머니", "age": 75, "traveler": "본인", "purchaser": "본인"}
        fast = self.recommendations(profile=adult, **conditions)
        slow = self.recommendations(profile=older, **conditions)
        self.assertEqual((fast["walking_speed"], slow["walking_speed"]), (1.2, 0.7))
        common = next(row for row in fast["items"] if row["minutes"] and row["facility"]["id"] in
                      {entry["facility"]["id"] for entry in slow["items"] if entry["minutes"]})
        slower = next(row for row in slow["items"] if row["facility"]["id"] == common["facility"]["id"])
        self.assertGreater(slower["minutes"], common["minutes"])
        self.assertGreater(slower["arrival"], common["arrival"])
        self.assertEqual(self.recommendations(profile={**adult, "userGender": "여성"}, **conditions)["items"], fast["items"])
        self.assertEqual(self.recommendations(profile=older, **conditions, speed=1.2)["items"], fast["items"])
        self.assertEqual(self.recommendations(profile=older, patient="본인")["walking_speed"], 1.2)
        self.assertEqual(self.recommendations(profile={}, traveler="본인")["applied"]["travelerAgeGroup"], None)

    def test_chat_separates_child_patient_from_adult_buyer(self):
        profile = {"userAgeGroup": "성인", "userGender": "남성"}
        first = reply(self.search, {"profile": profile, "prepare_only": True, "message": "나 열나요."})
        self.assertIn("체온", first["conversation_question"])
        second = reply(self.search, {"profile": profile, "state": first["state"], "prepare_only": True,
                                   "message": "아까는 내 약이라고 했는데 8세 아이 약이야. 내가 사러 걸어갈게."})
        state, roles = apply_profile({"profile": profile, **second["state"]})
        self.assertEqual((state["patient"], state["age"], roles["purchaserRelation"], roles["travelerAgeGroup"]),
                         ("아이", 8, "본인", "성인"))
        self.assertTrue(state["purchaser_12_plus"])
        self.assertIsNone(roles["patientGender"])
        answer = reply(self.search, {"profile": profile, "prepare_only": True, "state": first["state"],
                                    "message": "38도 정도고 오늘부터 그래."})
        self.assertEqual(answer["state"]["temperature_c"], 38)
        self.assertEqual(answer["state"]["symptom_duration"], "오늘부터")
        self.assertIn("safety_question", answer)

    def test_purchase_rules(self):
        product = {"medicine": "타이레놀정 500mg", "purchaser_age": 30}
        stores = self.recommendations(purpose="store", **product)
        self.assertTrue(stores["store_only"])
        self.assertTrue(all(r["facility"]["type"] == "store" and r["status"] == "registration" for r in stores["items"]))
        for changes in ({"medicine": "타이레놀"}, {"purchaser_age": 11}, {"packages": 2}, {"purchaser_elementary": True}):
            with self.subTest(changes=changes):
                result = self.recommendations(purpose="store", **{**product, **changes})
                self.assertTrue(result["store_conditions_unmet"])
                self.assertNotIn("store", {r["facility"]["type"] for r in result["items"]})
        unverified_buyer = self.recommendations(purpose="store", medicine=product["medicine"])
        self.assertTrue(unverified_buyer["store_only"])
        self.assertFalse(unverified_buyer["buyer_verified"])
        self.assertEqual({r["purchase_class"] for r in unverified_buyer["items"]}, {"B"})
        prescription = self.recommendations(purpose="store", prescription=True, **product)
        self.assertNotIn("store", {r["facility"]["type"] for r in prescription["items"]})
        chat = reply(self.search, {"message": "편의점에 타이레놀정 500mg, 구매자는 30세",
                                   "origin": self.origin, "demo_departure": self.conditions["departure"]})
        self.assertEqual(chat["result"]["items"], stores["items"])

    def test_tylenol_brand_accepts_a_category_or_exact_product(self):
        turn = reply(None, {"message": "타이레놀 파는 편의점", "prepare_only": True})
        self.assertIn("약 이름은 몰라도 돼요", turn["message"])
        ambiguous = self.recommendations(purpose="store", medicine="타이레놀", purchaser_age=30)
        self.assertTrue(ambiguous["store_conditions_unmet"])
        followup = reply(self.search, {"message": "타이레놀정500mg, 구매자는 12세 이상",
                                       "state": turn["state"], "origin": self.origin})
        self.assertTrue(followup["result"]["store_only"])
        self.assertTrue(all(item["facility"]["type"] == "store" for item in followup["result"]["items"]))

    def test_chat_offers_both_pharmacies_and_registered_stores(self):
        initial = reply(self.search, {"message": "약국이나 편의점이나 두통약 살 수 있는 곳 찾아줘", "prepare_only": True})
        self.assertEqual(initial["state"]["purpose"], "medicine")
        self.assertEqual(initial["state"]["medicine_category"], "해열진통제")
        self.assertIsNone(initial["store_question"])

        data = {"state": initial["state"], "origin": self.origin, "demo_departure": self.conditions["departure"]}
        product = reply(self.search, {**data, "message": "타이레놀정 500mg"})
        self.assertIsNone(product["store_question"])
        self.assertEqual({row["purchase_class"] for row in product["result"]["items"]}, {"B", "C"})

        for answer in ("구매자는 성인이에요", "12세 이상", "구매자는 30살"):
            with self.subTest(answer=answer):
                result = reply(self.search, {**data, "state": product["state"], "message": answer})
                types = {row["facility"]["type"] for row in result["result"]["items"]}
                self.assertTrue({"pharmacy", "store"}.issubset(types))
                self.assertIsNone(result["store_question"])
                self.assertIn("B" if answer == "12세 이상" else "A", {row["purchase_class"] for row in result["result"]["items"]})
        for answer in ("구매자는 12세 미만", "구매자는 12세이고 초등학생이에요",
                       "구매자는 초등학교 재학생이에요", "구매자는 만 11세예요"):
            with self.subTest(answer=answer):
                result = reply(self.search, {**data, "state": product["state"], "message": answer})
                self.assertNotIn("store", {row["facility"]["type"] for row in result["result"]["items"]})

    def test_symptom_search_matches_wizard_and_keeps_conversation_context(self):
        data = {"origin": self.origin, "demo_departure": self.conditions["departure"]}
        cases = [
            ("머리가 아픈데 두통약 살 곳 찾아줘.", "해열진통제"),
            ("소화가 안 되는데 근처에서 약 살 수 있어?", "소화제"),
            ("파스를 사고 싶어.", "파스"),
            ("감기약을 사고 싶은데 지금 밤이야.", "감기약"),
        ]
        for message, category in cases:
            with self.subTest(message=message):
                turn = reply(self.search, {**data, "message": message})
                self.assertEqual(turn["state"]["medicine_category"], category)
                self.assertFalse(turn["state"]["product_exact"])
                self.assertEqual({r["purchase_class"] for r in turn["result"]["items"]}, {"B", "C"})
                guided = self.recommendations(purpose="symptoms", symptoms=category)
                self.assertEqual(turn["result"]["items"], guided["items"])

        original = reply(self.search, {**data, "message": "파스를 사고 싶어. 걸어갈게."})
        followup = reply(self.search, {"state": original["state"], "message": "아까 위치는 그대로 두고 편의점도 검색해 줘."})
        self.assertEqual(followup["state"]["origin"], self.origin)
        self.assertEqual(followup["state"]["mode"], "walk")
        self.assertTrue(followup["state"]["store_intent"])
        self.assertEqual(followup["state"]["medicine_category"], "파스")
        for message in ("처방전이 있는데 약국 찾아줘.", "제품명을 모르지만 일반약국을 찾고 싶어.",
                        "약국이나 편의점에서 설사약 찾고 있어.", "임신 중인데 감기약 살 곳을 찾고 있어요."):
            with self.subTest(message=message):
                turn = reply(self.search, {**data, "message": message})
                self.assertEqual({r["purchase_class"] for r in turn["result"]["items"]}, {"C"})
        mother = reply(self.search, {**data, "message": "어머니가 드실 약인데 내가 사러 갈 거야."})
        self.assertEqual((mother["state"]["patient"], mother["state"]["purchaser"], mother["state"]["visitor"]),
                         ("어머니", "본인", "본인"))
        self.assertNotIn("purchaser_age", mother["state"])

    def test_safety_preempts_ai_and_it_cannot_select_an_unrelated_category(self):
        for message in ("갑자기 머리가 깨질 것처럼 아파.", "숨쉬기가 너무 힘들어.", "갑작스럽고 극심한 두통", "팔이 마비됐어요"):
            with self.subTest(message=message):
                turn = reply(self.search, {"message": message}, extract=lambda _: self.fail("sent to AI"))
                self.assertTrue(turn["urgent"])
                self.assertNotIn("result", turn)
        pending = reply(self.search, {"message": "두통이 심해요", "origin": self.origin})
        self.assertIn("safety_question", pending)
        self.assertNotIn("result", pending)
        confirmed = reply(self.search, {"message": "해당 없어요", "state": pending["state"]})
        self.assertIn("result", confirmed)
        fake = reply(self.search, {"message": "설사약을 찾고 있어요", "origin": self.origin},
                     extract=lambda _: {"intent_id": "cold", "purpose": "store"})
        self.assertEqual(fake["state"]["intent_id"], "diarrhea")
        self.assertEqual({row["purchase_class"] for row in fake["result"]["items"]}, {"C"})
        typo = reply(self.search, {"message": "두통얏 찾아줘", "origin": self.origin}, extract=lambda _: {"intent_id": "pain_fever"})
        self.assertEqual(typo["state"]["medicine_category"], "해열진통제")

    def test_conversation_times_and_safety(self):
        prepare = reply(None, {"message": "태평동에서 내일 밤 10시 반에 걸어갈 약국", "prepare_only": True})
        self.assertTrue(prepare["need_location"])
        self.assertEqual(prepare["state"]["location_hint"], "태평동")
        self.assertEqual(parse_time(prepare["state"]["departure"]).hour, 22)
        self.assertEqual(parse_time(prepare["state"]["departure"]).minute, 30)
        chat = reply(self.search, {"message": "숨이 안 쉬어져요", "origin": self.origin}, extract=lambda _: self.fail("sent to AI"))
        self.assertTrue(chat["urgent"])
        self.assertNotIn("result", chat)
        extracted = reply(None, {"message": "약 구매처", "prepare_only": True}, extract=lambda _: {"purpose": "pharmacy"})
        self.assertEqual(extracted["state"]["purpose"], "pharmacy")

    def test_ai_limits_and_explicit_fields(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        mock_model = {"output": [{"type": "message", "content": [{"type": "output_text",
                      "text": json.dumps({"purpose": "medicine", "medicine": "함약국", "unknown": "광고"})}]}]}
        with patch("ai.urlopen") as request, patch("ai.json.load", return_value=mock_model):
            for _ in range(4):
                self.assertEqual(ai.extract("찾고 있어요"), {"purpose": "medicine"})
            with self.assertRaisesRegex(AIUnavailable, "호출 한도"):
                ai.extract("찾고 있어요")
            self.assertEqual(request.call_count, 4)
            body = json.loads(request.call_args.args[0].data)
            self.assertFalse(body["store"])
            self.assertEqual(body["input"], "찾고 있어요")

    def test_ollama_cloud_uses_its_own_key_and_validates_response(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "ollama", "OLLAMA_API_KEY": "ollama-test-key",
                                       "OPENAI_API_KEY": "different-key"}, clear=True):
            ai = LocalAI()
        model_output = {"message": {"content": '```json\n{"purpose":"pharmacy","medicine":"지어낸 이름"}\n```'}}
        with patch("ai.urlopen") as send, patch("ai.json.load", side_effect=[model_output, {"message": {"content": "Oops"}}]):
            self.assertEqual(ai.extract("도보로 약국 찾아줘"), {"purpose": "pharmacy"})
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, "https://ollama.com/api/chat")
            self.assertEqual(request.get_header("Authorization"), "Bearer ollama-test-key")
            payload = json.loads(request.data)
            self.assertEqual(payload["model"], "gemma4:31b")
            self.assertFalse(payload["stream"])
            self.assertNotIn("format", payload)
            self.assertEqual(payload["messages"][-1], {"role": "user", "content": "도보로 약국 찾아줘"})
            with self.assertRaisesRegex(AIUnavailable, "검색 조건을 읽지"):
                ai.extract("약국 찾기")

    def test_ollama_auth_failure_explains_status_and_keeps_basic_search(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "ollama", "OLLAMA_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        error = HTTPError("https://ollama.com/api/chat", 401, "private response", {}, None)
        with patch("ai.urlopen", side_effect=error):
            result = reply(None, {"message": "걸어서 약국 찾아줘", "prepare_only": True}, extract=ai.extract)
        self.assertIn("Ollama Cloud HTTP 401", result["ai_notice"])
        self.assertNotIn("private response", result["ai_notice"])
        self.assertEqual(result["state"]["purpose"], "pharmacy")

    def test_gemini_function_call_preserves_context_without_sending_sensitive_text(self):
        env = {"NIGHTCARE_AI_PROVIDER": "gemini", "NIGHTCARE_AI_MODEL": "old-model",
               "GEMINI_API_KEY": "synthetic-gemini-key", "OLLAMA_API_KEY": "different-key",
               "NIGHTCARE_PUBLIC_AI": "0"}
        function = {"candidates": [{"content": {"parts": [{"functionCall": {
            "name": "apply_search_preferences", "args": {
                "mode": "walk", "route_profile": "no_stairs", "facility_preference": "night"
            }
        }}]}}]}
        with patch.dict("os.environ", env, clear=True):
            client = create_app(local_ai=True).test_client()
        with patch("ai.urlopen", return_value=BytesIO(json.dumps(function).encode())) as send:
            response = client.post("/api/chat", base_url="http://127.0.0.1:8766",
                headers={"Origin": "http://127.0.0.1:8766", "Sec-Fetch-Site": "same-origin"}, json={
                    "message": "걸어서 갈게. 심야약국 우선. 사례이름A 건강사례B 사례도로 123",
                    "ai_history": ["자동차, 과거사례C"], "ai_opt_in": True, "prepare_only": True,
                    "profile": {"userAgeGroup": "성인", "userGender": "여성"},
                    "origin": {**self.origin, "label": "주소사례D"},
                    "state": {"purpose": "pharmacy", "route_profile": "comfortable",
                              "patient": "본인", "symptoms": "사례증상E"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["ai_source"], "ai")
        self.assertEqual(response.json["state"]["mode"], "walk")
        self.assertEqual(response.json["state"]["route_profile"], "comfortable")
        self.assertEqual(response.json["state"]["facility_preference"], "night")
        self.assertEqual(response.json["state"]["symptoms"], "사례증상E")
        request = send.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/gemini-3.1-flash-lite:generateContent"))
        self.assertEqual(request.get_header("X-goog-api-key"), "synthetic-gemini-key")
        self.assertIsNone(request.get_header("Authorization"))
        payload = json.loads(request.data)
        data = json.loads(payload["contents"][0]["parts"][0]["text"])
        self.assertEqual(data, {"previousSelection": {"purpose": "pharmacy", "route_profile": "comfortable"},
                                "recentSearchSignals": [{"mode": "drive"}],
                                "latestSearchSignals": {"mode": "walk", "facility_preference": "night"},
                                "originAlreadySelected": True})
        self.assertEqual(payload["toolConfig"]["functionCallingConfig"]["mode"], "ANY")
        self.assertEqual(send.call_count, 1)

    def test_gemini_http_429_stops_requests_without_changing_models(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "gemini", "GEMINI_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        error = HTTPError(ai.url, 429, "Too Many Requests", {"Retry-After": "90"},
                          BytesIO(b'{"error":"private provider diagnostics"}'))
        with patch("ai.urlopen", side_effect=error) as send:
            with self.assertRaisesRegex(AIUnavailable, "HTTP 429"):
                ai.extract("도보")
            with self.assertRaisesRegex(AIUnavailable, "사용 한도"):
                ai.extract("도보")
        self.assertEqual(send.call_count, 1)

    def test_gemini_failures_leave_real_citizen_search_available(self):
        cases = (
            (HTTPError("", 400, "", {}, BytesIO(b'{"reason":"API_KEY_INVALID"}')), "인증"),
            (HTTPError("", 503, "", {}, BytesIO(b"private payload")), "HTTP 503"),
            (URLError("private diagnostic"), "연결"),
            (None, "검색 조건을 읽지 못했어요"),
        )
        for failure, expected in cases:
            with self.subTest(expected=expected):
                with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "gemini", "GEMINI_API_KEY": "test-key"}):
                    ai = LocalAI()
                wrong_function = {"candidates": [{"content": {"parts": [{"functionCall": {
                    "name": "unknown_function", "args": {"origin": "private payload"}
                }}]}}]}
                with patch("ai.urlopen", side_effect=failure, return_value=BytesIO(json.dumps(wrong_function).encode())):
                    output = reply(self.search, {**self.conditions, "state": {"departure": self.conditions["departure"]},
                                                 "message": "운영 중인 약국 찾아줘", "auto_search": True},
                                   extract=ai.extract)
                self.assertEqual(output["ai_source"], "fallback")
                self.assertIn(expected, output["ai_notice"])
                self.assertNotIn("private", output["ai_notice"])
                self.assertTrue(output["recommendation_executed"])
                self.assertTrue(output["result"]["items"])

    def test_public_groq_uses_only_validated_search_preferences(self):
        variables = {"NIGHTCARE_PUBLIC_AI": "1", "NIGHTCARE_AI_PROVIDER": "groq",
                     "NIGHTCARE_AI_MODEL": "openai/gpt-oss-20b", "GROQ_API_KEY": "synthetic-key"}
        with patch.dict("os.environ", variables):
            client = create_app().test_client()
        origin = "https://nightcare.example"
        headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
        values = {"message": "도보로 갈게요. 주소사례 건강사례", "ai_history": ["자동차 예전대화사례"],
                  "state": {"purpose": "pharmacy", "symptoms": "증상사례"},
                  "origin": {**self.origin, "label": "위치사례"}, "prepare_only": True}
        self.assertEqual(client.get("/api/config", base_url=origin).json["ai_provider"], "groq")
        function = {"choices": [{"message": {"tool_calls": [{"type": "function", "function": {
            "name": "apply_search_preferences",
            "arguments": json.dumps({"mode": "walk", "route_profile": "comfortable"}),
        }}]}}]}
        with patch("ai.urlopen", return_value=BytesIO(json.dumps(function).encode())) as send:
            no_consent = client.post("/api/chat", base_url=origin, headers=headers, json=values)
            self.assertEqual(no_consent.json["ai_source"], "rules")
            local_turn = client.post("/api/chat", base_url=origin, headers=headers,
                                     json={**values, "message": "본인", "ai_opt_in": True})
            self.assertEqual(local_turn.json["ai_source"], "rules")
            send.assert_not_called()
            result = client.post("/api/chat", base_url=origin, headers=headers, json={**values, "ai_opt_in": True})
            self.assertEqual(result.json["ai_source"], "ai")
            self.assertEqual(result.json["state"]["mode"], "walk")
            self.assertIn("mode", result.json["ai_applied_fields"])
            self.assertNotEqual(result.json["state"].get("route_profile"), "comfortable")
            request = send.call_args.args[0]
            sent = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-key")
        self.assertEqual(sent["model"], "openai/gpt-oss-20b")
        self.assertNotIn("service_tier", sent)
        self.assertEqual(sent["tool_choice"], "required")
        self.assertEqual(json.loads(sent["messages"][-1]["content"]), {
            "previousSelection": {"purpose": "pharmacy"}, "recentSearchSignals": [{"mode": "drive"}],
            "latestSearchSignals": {"mode": "walk"}, "originAlreadySelected": True,
        })

    def test_groq_public_tool_400_retries_with_typed_search_preferences(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "groq", "GROQ_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        error = HTTPError(ai.url, 400, "Bad Request", {},
                          BytesIO(b'{"error":{"code":"tool_use_failed","failed_generation":"private text"}}'))
        completion = {"choices": [{"message": {"content": json.dumps({
            "purpose": None, "mode": "walk", "route_profile": "comfortable", "facility_preference": None,
        })}}]}
        with patch("ai.urlopen", side_effect=[error, BytesIO(json.dumps(completion).encode())]) as send:
            self.assertEqual(ai.extract("도보로 가요. 주소사례", preferences_only=True), {"mode": "walk"})
        first, second = [json.loads(call.args[0].data) for call in send.call_args_list]
        self.assertEqual(first["messages"][-1]["content"], second["messages"][-1]["content"])
        self.assertNotIn("주소사례", json.dumps(second, ensure_ascii=False))
        self.assertNotIn("tools", second)
        self.assertTrue(second["response_format"]["json_schema"]["strict"])

    def test_xai_uses_grok_responses_with_a_separate_key(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "xai", "XAI_API_KEY": "xai-test-key",
                                       "OLLAMA_API_KEY": "different-key"}, clear=True):
            ai = LocalAI()
        response = {"output": [{"type": "message", "content": [{"type": "output_text",
                    "text": json.dumps({"purpose": "pharmacy", "mode": "walk"})}]}]}
        with patch("ai.urlopen") as send, patch("ai.json.load", return_value=response):
            self.assertEqual(ai.extract("걸어서 갈 약국"), {"purpose": "pharmacy", "mode": "walk"})
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.x.ai/v1/responses")
        self.assertEqual(request.get_header("Authorization"), "Bearer xai-test-key")
        body = json.loads(request.data)
        self.assertEqual(body["model"], "grok-4.20-0309-non-reasoning")
        self.assertFalse(body["store"])
        self.assertEqual(body["input"][-1], {"role": "user", "content": [
            {"type": "input_text", "text": "걸어서 갈 약국"}]})
        self.assertEqual(body["text"]["format"]["type"], "json_schema")
        self.assertEqual(body["text"]["format"]["schema"]["properties"]["mode"]["type"], ["string", "null"])

    def test_xai_http_400_schema_error_retries_with_text_json(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "xai", "XAI_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        rejection = HTTPError(ai.url, 400, "Bad Request", {},
                              BytesIO(b'{"error":"Invalid request: JSON schema validation failed"}'))
        reply_json = {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": '```json\n{"purpose":"pharmacy","location":"guessed"}\n```'}]}]}
        with patch("ai.urlopen", side_effect=[rejection, BytesIO(json.dumps(reply_json).encode())]) as send:
            self.assertEqual(ai.extract("걸어서 갈 약국"), {"purpose": "pharmacy"})
        self.assertEqual(send.call_count, 2)
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload["text"]["format"]["type"], "text")
        self.assertFalse(payload["store"])

    def test_xai_http_400_bad_key_does_not_retry_or_expose_key(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "xai", "XAI_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        rejection = HTTPError(ai.url, 400, "Bad Request", {},
                              BytesIO(b'{"error":"Incorrect API key provided: test-key"}'))
        with patch("ai.urlopen", side_effect=rejection) as send:
            result = reply(None, {"message": "걸어서 갈 약국"}, extract=ai.extract)
        send.assert_called_once()
        self.assertIn("xAI API 키 인증에 실패", result["ai_notice"])
        self.assertNotIn("test-key", result["ai_notice"])

    def test_groq_structured_search_and_rate_limited_fallback(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "groq", "GROQ_API_KEY": "groq-test-key",
                                       "XAI_API_KEY": "different-key"}, clear=True):
            ai = LocalAI()
        mock_output = {"choices": [{"message": {"content": json.dumps({
            "purpose": "pharmacy", "mode": "walk", "medicine": "지어낸 약 이름"})}}]}
        rejection = HTTPError(ai.url, 429, "Too Many Requests", {}, BytesIO(b'{}'))
        with patch("ai.urlopen", side_effect=[BytesIO(json.dumps(mock_output).encode()), rejection]) as send:
            self.assertEqual(ai.extract("걸어서 갈 약국"), {"purpose": "pharmacy", "mode": "walk"})
            request = send.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.groq.com/openai/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer groq-test-key")
            self.assertEqual(request.get_header("User-agent"), "NightCare/1.0")
            body = json.loads(request.data)
            self.assertEqual(body["model"], "openai/gpt-oss-20b")
            self.assertEqual(body["messages"][-1]["content"], "걸어서 갈 약국")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertIn('"intent_id"', body["messages"][0]["content"])
            self.assertNotIn("service_tier", body)
            fallback = reply(None, {"message": "걸어서 갈 약국"}, extract=ai.extract)
            self.assertIn("GroqCloud HTTP 429", fallback["ai_notice"])
            self.assertEqual(fallback["state"]["purpose"], "pharmacy")
            self.assertEqual(send.call_count, 2)

    def test_groq_bad_request_reports_only_sanitized_error(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "groq", "GROQ_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        error_body = b'{"error":{"code":"json_validate_failed","failed_generation":"private text"}}'
        error = HTTPError(ai.url, 400, "Bad Request", {}, BytesIO(error_body))
        with patch("ai.urlopen", side_effect=error):
            with self.assertRaises(AIUnavailable) as outcome:
                ai.extract("도보로 약국을 찾아줘")
        self.assertIn("JSON 형식 검증", str(outcome.exception))
        self.assertNotIn("private text", str(outcome.exception))

    def test_fever_followup_keeps_context_and_location_question_waits(self):
        first = reply(None, {"message": "나 열나요.", "prepare_only": True})
        self.assertEqual(first["state"]["intent_id"], "fever")
        self.assertNotIn("need_location", first)
        self.assertIn("체온", first["conversation_question"])
        self.assertIn("해열제", first["medicine_info"]["text"])
        self.assertEqual(first["medicine_product"]["name"], "타이레놀정 500mg")
        next_turn = reply(None, {"message": "약먹어야할것같아.", "state": first["state"], "prepare_only": True})
        self.assertEqual(next_turn["state"]["intent_id"], "fever")
        self.assertTrue(next_turn["need_location"])
        self.assertIn("발열", next_turn["conversation_note"])
        self.assertNotIn("conversation_question", next_turn)

    def test_groq_payload_includes_consented_context_and_validates_latest_excerpt(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "groq", "GROQ_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        mock = {"choices": [{"message": {"content": '{"symptoms":"나 열나요","intent_id":"fever"}'}}]}
        with patch("ai.urlopen", return_value=BytesIO(json.dumps(mock).encode())) as send:
            context = role_context({"userAgeGroup": "성인", "userGender": "남성"}, {})
            self.assertEqual(ai.extract("약먹어야할것같아", ("나 열나요",), "fever", context), {"intent_id": "fever"})
        messages = json.loads(send.call_args.args[0].data)["messages"]
        self.assertIn("NightCare AI", messages[0]["content"])
        self.assertIn("Previously verified purchase intent: fever", messages[0]["content"])
        self.assertIn('"userGender": "남성"', messages[0]["content"])
        self.assertIn('"patientRelation": null', messages[0]["content"])
        self.assertEqual([item["content"] for item in messages[1:]], ["나 열나요", "약먹어야할것같아"])

    def test_groq_forbidden_distinguishes_edge_block_and_model_permissions(self):
        with patch.dict("os.environ", {"NIGHTCARE_AI_PROVIDER": "groq", "GROQ_API_KEY": "test-key"}, clear=True):
            ai = LocalAI()
        for body, hint in (
            (b"error code: 1010", "Cloudflare 1010"),
            (b'{"error":{"code":"model_permission_blocked_org","message":"secret"}}', "model_permission_blocked_org"),
            (b'{"error":{"code":"model_permission_blocked_project","message":"secret"}}', "model_permission_blocked_project"),
        ):
            with self.subTest(hint=hint):
                rejection = HTTPError(ai.url, 403, "Forbidden", {}, BytesIO(body))
                with patch("ai.urlopen", side_effect=rejection):
                    result = reply(None, {"message": "걸어서 갈 약국"}, extract=ai.extract)
                self.assertIn(hint, result["ai_notice"])
                self.assertNotIn("secret", result["ai_notice"])

    def test_research_statistics_are_separate(self):
        rows = research_statistics()
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["reference"], "20250630")
        self.assertEqual(len(research_grids()), 617)
        json.dumps(self.search.map, allow_nan=False)

    def test_step_8_routes_40(self):
        with (WEB_DATA / "21_route_test_results.csv").open(encoding="utf-8-sig", newline="") as stream:
            cases = list(csv.DictReader(stream))
        self.assertEqual(len(cases), 40)
        # The published research scenarios use the historical facility file.
        research_search = Search(use_current_stores=False)
        graph = research_search.engine.g
        eligible = [f["properties"] for f in research_search.engine.features if f["properties"]["network_snap_eligible"]]
        by_variant = {}
        for case in cases:
            with self.subTest(origin=case["origin"], mode=case["mode"], category=case["category"]):
                demo = self.search.map["demo"][case["origin"]]
                no_steps = case["mode"] == "mapped_steps_excluded"
                key = demo["node"], no_steps
                if key not in by_variant:
                    view = nx.subgraph_view(graph, filter_edge=lambda u, v, k:
                                            not (no_steps and graph[u][v][k]["steps"]))
                    by_variant[key] = nx.single_source_dijkstra_path_length(view, demo["node"], weight="length_m")
                distances = by_variant[key]
                distance, facility_id = min(
                    (distances[f["routing_node_id"]], f["facility_id"]) for f in eligible
                    if f["facility_category"] == case["category"] and f["routing_node_id"] in distances
                )
                self.assertEqual(facility_id, case["facility_id"])
                self.assertAlmostEqual(distance, float(case["distance_m"]), places=2)
                conditions = dict(self.conditions, origin=demo, route_profile="no_stairs" if no_steps else "fastest")
                if case["category"] == "medicine_store":
                    conditions.update(purpose="store", medicine="타이레놀정 500mg", purchaser_age=30)
                mapped_route = research_search.recommendations(conditions, facility_id)["items"][0]["route"]
                self.assertEqual(mapped_route["distance"], round(distance, 2))
                self.assertTrue(mapped_route["points"])
                self.assertEqual(round(distance / 0.7 / 60, 2), float(case["elderly_minutes"]))
                self.assertEqual(round(distance / 1.2 / 60, 2), float(case["adult_minutes"]))

    def test_step_9_replays_original_72_without_overwriting_results(self):
        files = ("13_safety_medicines.json", "19_facilities_routing_ready.geojson", "20_walking_network_graph.graphml",
                 "22_network_validation.json", "24_recommendation_engine.py", "25_test_recommendations.py")
        with tempfile.TemporaryDirectory() as folder:
            for name in files:
                shutil.copyfile(WEB_DATA / name, Path(folder) / name)
            run = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(folder) / files[-1])],
                                 capture_output=True, encoding="utf-8", timeout=120)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS 72", run.stdout)


if __name__ == "__main__":
    unittest.main()
