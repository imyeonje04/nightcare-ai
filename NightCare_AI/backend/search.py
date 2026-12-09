import csv
import importlib
import math
import sys
from datetime import datetime, timedelta
from functools import lru_cache

from holidays import country_holidays
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

from catalog import TO_XY, WEB_DATA, data_file, facility_catalog, metric_road_lengths, spatial_data
from purchase_intents import RULES, SAFETY_CHECK, classify, emergency, needs_counsel, product_category
from user_profile import apply_profile

sys.path.insert(0, str(WEB_DATA))
engine_module = importlib.import_module("24_recommendation_engine")
KST = engine_module.KST
ROUTE_PROFILES = ("fastest", "no_stairs", "comfortable")
MAX_ORIGIN_CONNECT_M = 75
MAX_NEARBY_STEP_FREE_ENTRY_M = 15
MEDICINES = data_file("13_safety_medicines.json")
STORE_PRODUCTS = tuple(p["product_name"] for p in MEDICINES["products"] if p["registered_store_sale_designated"])
PURPOSES = {"pharmacy": "pharmacy", "prescription": "prescription", "store": "store",
            "medicine": "product", "symptoms": "unknown_medicine"}
STATUSES = {"scheduled_open": "scheduled", "closing_soon": "near", "scheduled_closed": "outside",
            "conflict_confirmation": "conflict", "unknown_hours": "unknown", "registration_only": "registration"}
PRIORITY = {"scheduled": 0, "near": 1, "conflict": 2, "unknown": 3, "registration": 3, "outside": 4}


def parse_time(value):
    if not value:
        return datetime.now(KST)
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=KST) if parsed.tzinfo is None else parsed.astimezone(KST)


@lru_cache(maxsize=8)
def holidays_in(year):
    return frozenset(day.isoformat() for day in country_holidays("KR", years=year))


def comfort_attributes(road, elevation):
    def tag(key):
        return str(road.get(key) or "").strip().lower()

    incline = tag("incline") not in ("", "no", "0", "0%", "0°")
    rough = tag("surface") in {"ground", "unpaved", "gravel", "dirt", "sand", "mud", "sett"} or tag("smoothness") in {
        "bad", "very_bad", "horrible", "very_horrible", "impassable"
    }
    pedestrian = tag("highway") in {"footway", "pedestrian", "path", "connector"} or tag("foot") == "designated"
    sidewalk = any(tag(key) in {"both", "left", "right", "yes"} for key in ("sidewalk", "sidewalk:left", "sidewalk:right"))
    road_cost = 0 if pedestrian or sidewalk else 0.35 if tag("highway") in {"primary", "secondary", "tertiary"} or tag("sidewalk") == "no" else 0.15
    grade = sum(elevation) / road["length_m"] if elevation is not None and road["length_m"] else 0
    # Keep the slope penalty symmetric on the undirected graph. Limit the
    # influence of noisy grades on short edges and avoid counting slopes twice.
    slope_cost = max(0.65 * incline, min(1.2, 6 * max(0, grade - 0.03)))
    return incline, rough, road_cost + slope_cost + 0.45 * rough + 0.35 * (tag("wheelchair") == "no")


def walk_elevation():
    source = WEB_DATA / "29_walk_elevation.csv"
    if not source.is_file():
        return {}
    with source.open(encoding="utf-8", newline="") as file:
        return {(row["start"], row["end"]): (float(row["ascent_m"]), float(row["descent_m"]))
                for row in csv.DictReader(file)}


def apply_store_map_review(registry, review):
    stores = []
    for row in registry["stores"]:
        change = review["changes"].get(row["facility_id"])
        if not change or (row["name"], row["address"]) != (change["registered_name"], change["address"]):
            stores.append(row)
            continue
        if not change.get("exclude"):
            stores.append({**row, "name": change["name"], "phone": None,
                           "registration_pending": not change["registration_confirmed"]})
    return {**registry, "stores": stores}


class Search:
    def __init__(self, *, use_current_stores=True):
        self.engine = engine_module.Engine(WEB_DATA)
        if use_current_stores:
            original_registry = data_file("30_store_registry.json")
            review = data_file("31_store_map_review.json")
            registry = apply_store_map_review(original_registry, review)
            self.engine.apply_store_registry(registry)
        self.facilities, self.stats = facility_catalog(self.engine.features)
        if use_current_stores:
            self.stats["store_registry"] = {
                "checked_on": registry["checked_on"], "latest_record_update": registry["latest_record_update"],
                "listed": registry["listed_count"], "duplicate": registry["duplicate_count"],
                "unlocated": len(registry["unlocated"]),
                "prior_coordinates": sum("coordinates" not in row for row in registry["stores"]),
                "reviewed_on": review["checked_on"],
                "excluded_after_review": len(original_registry["stores"]) - len(registry["stores"]),
                "registration_pending": sum(row.get("registration_pending", False) for row in registry["stores"]),
            }
        self.by_id = {record["id"]: record for record in self.facilities}
        self.properties = {f["properties"]["facility_id"]: f["properties"] for f in self.engine.features}
        self.map, roads = spatial_data()
        metric_lengths = metric_road_lengths()
        self.stats["metric_road_km"] = round(sum(metric_lengths.values()) / 1000, 2) if metric_lengths else None
        road_tags = {str(f["properties"]["osm_id"]): f["properties"] for f in roads}
        elevation = walk_elevation()
        self.origin_edges, segments = [], []
        graph = self.engine.g
        for u, v, key, edge in graph.edges(keys=True, data=True):
            at_ground = edge["highway"] != "connector" and all(
                edge.get(tag) in ("", None, "no", "0") for tag in ("bridge", "tunnel", "layer")
            )
            heights = elevation.get((min(u, v), max(u, v))) if at_ground and not edge["steps"] else None
            grade, rough, penalty = comfort_attributes({**road_tags.get(edge["osm_id"], {}), **edge}, heights)
            edge.update(tagged_incline=grade, tagged_rough=rough, elevation=heights,
                        comfort_cost=edge["length_m"] * (1 + penalty))
            if not at_ground:
                continue
            segments.append(LineString([(graph.nodes[n]["x"], graph.nodes[n]["y"]) for n in (u, v)]))
            self.origin_edges.append((u, v, key, edge))
        self.origin_tree = STRtree(segments)

    def snap_origin(self, point, avoid_steps=False):
        indices = self.origin_tree.query_nearest(point, max_distance=MAX_ORIGIN_CONNECT_M)
        if not len(indices):
            return None
        index = min(indices, key=lambda i: (self.origin_edges[i][3]["steps"], i))
        if avoid_steps and self.origin_edges[index][3]["steps"]:
            nearby = self.origin_tree.query(point, predicate="dwithin", distance=MAX_NEARBY_STEP_FREE_ENTRY_M)
            index = min((i for i in nearby if not self.origin_edges[i][3]["steps"]),
                        key=lambda i: (self.origin_tree.geometries[i].distance(point), i), default=index)
        line = self.origin_tree.geometries[index]
        fraction = line.project(point, normalized=True)
        entry = line.interpolate(fraction, normalized=True)
        u, v, key, _ = self.origin_edges[index]
        return u, v, key, entry.x, entry.y, point.distance(entry), fraction

    def locate(self, data):
        location = data.get("origin")
        if not location:
            raise ValueError("먼저 출발 위치를 선택해 주세요.")
        lat, lon = float(location["lat"]), float(location["lon"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("좌표를 확인해 주세요.")
        x, y = TO_XY.transform(lon, lat)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("좌표를 확인해 주세요.")
        return Point(x, y)

    def route_geometry(self, row, origin, profile, cost, segment):
        graph = self.engine.g
        nodes = row["path_nodes"]
        points = [[graph.nodes[n]["x"], graph.nodes[n]["y"]] for n in nodes]
        edges = [
            min((e for e in graph[u][v].values() if profile == "fastest" or not e["steps"]),
                key=lambda edge: edge[cost])
            for u, v in zip(nodes, nodes[1:])
        ]
        start = [origin.x, origin.y]
        entry = list(segment[3:5]) if segment else points[0]
        connectors = [[start, entry]] if math.dist(start, entry) > 0.1 else []
        road = [points[0]]
        for i, edge in enumerate(edges):
            if edge["highway"] == "connector":
                if edge["length_m"] > 0.1:
                    connectors.append(points[i:i+2])
            else:
                if len(road) == 1:
                    road[0] = points[i]
                road.append(points[i+1])
        partial = row["origin_part_m"]
        snap_edge = graph[segment[0]][segment[1]][segment[2]] if segment else {}
        ascent, descent, covered, uncovered = 0., 0., 0., 0.
        terrain = [(u < v, edge, edge["length_m"]) for u, v, edge in zip(nodes, nodes[1:], edges)
                   if edge["highway"] != "connector"]
        if partial > 0.1:
            road.insert(0, entry)
            terrain.append((nodes[0] == max(segment[:2]), snap_edge, partial))
        for forward, edge, length in terrain:
            if edge["elevation"] is None:
                uncovered += length
                continue
            covered += length
            up, down = edge["elevation"] if forward else edge["elevation"][::-1]
            fraction = length / edge["length_m"] if edge["length_m"] else 0
            ascent += up * fraction
            descent += down * fraction
        return {
            "distance": row["distance_m"], "points": road, "connectors": connectors, "profile": profile,
            "trace": [start, entry, *points],
            "dem_ascent_m": round(ascent, 1), "dem_descent_m": round(descent, 1),
            "dem_covered_m": round(covered, 1), "dem_uncovered_m": round(uncovered, 1),
            **{field: round(sum(e["length_m"] for e in edges if e[tag]) + partial * bool(snap_edge.get(tag)))
               for field, tag in (("tagged_steps_m", "steps"), ("tagged_incline_m", "tagged_incline"),
                                  ("tagged_rough_m", "tagged_rough"))},
        }

    def open_pharmacies(self):
        now = datetime.now(KST)
        dates = holidays_in(now.year) | holidays_in((now - timedelta(days=1)).year)
        rows = []
        for facility in self.facilities:
            if facility["type"] == "store":
                continue
            status = engine_module.schedule(self.properties[facility["id"]], now, dates, 10)[0]
            if status in ("scheduled_open", "closing_soon"):
                rows.append({"id": facility["id"], "status": STATUSES[status]})
        return rows

    def recommendations(self, data, include_id=None):
        data, roles = apply_profile(data)
        description = f"{data.get('medicine', '')} {data.get('symptoms', '')}"
        if data.get("urgent") or emergency(description):
            return {"urgent": True, "items": []}
        if data.get("safety_status") == "pending" or (SAFETY_CHECK.search(description) and data.get("safety_status") != "answered"):
            return {"safety_question": RULES["safety_followup"], "urgent": False, "items": []}
        if include_id is None:
            include_id = data.get("facility_id")
        if include_id is not None and (not isinstance(include_id, str) or include_id not in self.by_id):
            raise ValueError("찾으려는 시설을 다시 선택해 주세요.")
        point = self.locate(data)
        mode = data.get("mode", "walk")
        profile = data.get("route_profile", "fastest")
        if mode not in ("walk", "drive") or profile not in ROUTE_PROFILES:
            raise ValueError("이동수단과 경로 설정을 확인해 주세요.")
        speed = float(data.get("speed", 0.7 if data.get("walk") == "slow" else 1.2))
        buffer = float(data.get("buffer", 10))
        if not 0.3 <= speed <= 2.5 or not 0 <= buffer <= 60:
            raise ValueError("보행속도(0.3~2.5m/s) 또는 운영 종료 여유시간(0~60분)을 확인해 주세요.")
        depart, now = parse_time(data.get("departure")), datetime.now(KST)
        dates = holidays_in(depart.year - 1) | holidays_in(depart.year) | holidays_in(depart.year + 1)
        purpose = data.get("purpose", "pharmacy")
        if purpose not in PURPOSES:
            raise ValueError("검색 목적을 확인해 주세요.")
        classified = classify(description, data.get("intent_id"))
        if data.get("prescription") is True or (classified and classified["intent_id"] == "prescription"):
            purpose = "prescription"
        medicine = data.get("medicine") or ""
        purchaser_age = data.get("purchaser_age")
        if purchaser_age is not None and (type(purchaser_age) is not int or not 0 <= purchaser_age <= 130):
            raise ValueError("구매자의 나이를 확인해 주세요.")
        packages = data.get("packages", 1)
        if type(packages) is not int or packages < 1:
            raise ValueError("구매 수량을 확인해 주세요.")
        exact_category = product_category(medicine)
        scope_category = classified and classified["related_medicine_category"]
        if classified and "registered_store" not in classified["facility_scope"]:
            exact_category = None
        category = exact_category or scope_category
        minimum_age = MEDICINES["rules"]["minimum_purchaser_age_years"]
        buyer_restricted = data.get("purchaser_elementary") is True or purchaser_age is not None and purchaser_age < minimum_age
        age_confirmed = purchaser_age is not None or data.get("purchaser_12_plus") is True
        school_confirmed = (data.get("purchaser_elementary") is False or data.get("purchaser_adult") is True
                            or purchaser_age is not None and purchaser_age >= 18)
        buyer_verified = age_confirmed and school_confirmed and not buyer_restricted
        consult = needs_counsel(data)
        store_relevant = bool(category) and purpose in ("medicine", "store", "symptoms")
        allow_store = (store_relevant and not buyer_restricted
                       and not consult and packages == MEDICINES["rules"]["maximum_packages_per_sale"])
        exact_verified = bool(allow_store and exact_category and buyer_verified)
        store_only = purpose == "store" and allow_store
        engine_purpose = ("store" if store_only else "product") if allow_store else (
            "unknown_medicine" if purpose in ("medicine", "store", "symptoms") else PURPOSES[purpose])
        preference = data.get("facility_preference") or "any"
        if preference not in ("any", "pharmacy", "night", "other", "store"):
            raise ValueError("시설 유형 선호를 확인해 주세요.")
        facility_type = data.get("facility_type")
        if facility_type not in (None, "pharmacy", "night", "other"):
            raise ValueError("검색할 약국 유형을 확인해 주세요.")
        origin = data["origin"]
        anchor = next((p["node"] for p in self.map["demo"].values()
                       if p["node"] == origin.get("node") and math.hypot(p["x"]-point.x, p["y"]-point.y) < 0.05), None)
        cost = "comfort_cost" if profile == "comfortable" else "length_m"
        segment = self.snap_origin(point) if mode == "walk" and anchor is None else None
        origin_approach_unverified = False
        if segment and profile != "fastest" and self.engine.g[segment[0]][segment[1]][segment[2]]["steps"]:
            nearby_segment = self.snap_origin(point, avoid_steps=True)
            origin_approach_unverified = nearby_segment != segment
            segment = nearby_segment
        if mode == "walk" and anchor is None and segment is None:
            engine_result = {"status": "origin_outside_network", "results": []}
        else:
            engine_result = self.engine.recommend(
                purpose=engine_purpose, departure=depart, product=medicine,
                purchaser_age=minimum_age if buyer_verified and purchaser_age is None else purchaser_age,
                origin_node=anchor, origin_segment=segment, speed=speed, packages=packages,
                avoid_steps=profile != "fastest", holiday_dates=dates, mode=mode, limit=len(self.facilities),
                include_closed=True, facility_id=include_id, buffer=buffer, cost=cost,
                related_category=category if allow_store and not exact_verified else None,
            )
        failure = {"unsupported_mode": "drive_unsupported", "origin_outside_network": "origin_off_network",
                   "origin_profile_unavailable": "origin_on_steps"}.get(engine_result["status"])
        routes = {row["facility_id"]: row for row in engine_result["results"]}
        records = [
            f for f in ([self.by_id[include_id]] if include_id else self.facilities)
            if (f["type"] == "store" and allow_store and not f["registration_pending"])
            or (f["type"] != "store" and not store_only)
        ]
        now_dates = holidays_in(now.year) | holidays_in((now - timedelta(days=1)).year)
        items = []
        for facility in records:
            if facility_type and facility["type"] != facility_type:
                continue
            ident = facility["id"]
            row = routes.get(ident)
            props = self.properties[ident]
            status = STATUSES[row["status"]] if row else "registration" if facility["type"] == "store" else "unknown"
            problem = failure
            if row is None and not problem:
                if not props["network_coordinate_eligible_provisional"]:
                    problem = "coordinate_review"
                elif not props["network_snap_eligible"]:
                    problem = "facility_off_network"
                else:
                    problem = "disconnected"
            margin = row["remaining_minutes"] if row else None
            closes = (datetime.fromtimestamp(round(parse_time(row["arrival"]).timestamp() + margin * 60), KST).isoformat()
                      if margin is not None else None)
            current = engine_module.schedule(props, now, now_dates, buffer)[0]
            if (data.get("available_only") is True and mode == "drive" and
                    abs((depart - now).total_seconds()) < 60 and
                    current in ("scheduled_open", "closing_soon")):
                status = "open_now"
            route = self.route_geometry(row, point, profile, cost, segment) if row else None
            if route and origin_approach_unverified:
                route["origin_approach_unverified"] = True
            items.append({
                "facility": facility, "status": status, "failure": problem, "closes": closes, "margin": margin,
                "straight": round(math.hypot(point.x-facility["x"], point.y-facility["y"])),
                "arrival": row["arrival"] if row else None, "minutes": row["minutes"] if row else None,
                "route": route,
                "now_status": STATUSES[current],
                "holiday": parse_time(row["arrival"]).date().isoformat() in dates if row else None,
                "preferred": facility["type"] == preference,
                "purchase_class": ("A" if exact_verified else "B") if facility["type"] == "store" else "C",
            })
        if not failure and not include_id and items and not routes:
            failure = "disconnected"
        strict = data.get("available_only") is True
        if strict:
            items = [item for item in items if item["status"] in ("scheduled", "near", "registration", "open_now")]
        items.sort(key=lambda r: (PRIORITY[r["status"]] if r["route"] else 5, not r["preferred"],
                                  r["minutes"] if r["route"] else r["straight"], r["facility"]["id"]))
        ranked = items[:12]
        chosen = {r["facility"]["id"] for r in ranked}
        extra_types = ("store",) if strict else ("night", "store") if allow_store and not store_only else ("night",)
        extras = [r for r in items if r["facility"]["id"] not in chosen and
                  r["facility"]["type"] in extra_types]
        return {"items": ranked + extras[:7], "total": len(items), "failure": failure, "urgent": False,
                "medicine_scope": "listed" if exact_category else "category" if scope_category else "unconfirmed", "store_only": store_only,
                "store_conditions_unmet": purpose == "store" and not allow_store,
                "related_medicine_category": category, "buyer_verified": buyer_verified,
                "store_restriction": ("buyer" if buyer_restricted else "consultation" if consult else
                "quantity" if packages > MEDICINES["rules"]["maximum_packages_per_sale"] else None)
                if store_relevant or purpose == "store" else None,
                "applied": {key: roles[key] for key in ("patientRelation", "patientAgeGroup",
                                                         "travelerRelation", "travelerAgeGroup")},
                "walking_speed": speed if mode == "walk" else None,
                "route_profile": profile, "departure": depart.isoformat(), "now": now.isoformat()}
