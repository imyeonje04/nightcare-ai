import argparse
from functools import cached_property
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from pyproj.exceptions import ProjError
from waitress import serve

from ai import LocalAI, public_search_signals
from catalog import TO_LONLAT, research_grids, research_statistics
from chat import reply
from geocode import AddressSearch, AddressSearchError
from medicines import MedicineSearch
from purchase_intents import INTENTS, classify, product_category
from search import Search, STORE_PRODUCTS, ROUTE_PROFILES
from settings import setting
from user_profile import role_context

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
NOT_FOUND = "요청하신 정보를 찾을 수 없어요."


class Services:
    def __init__(self, enable_ai):
        self.search = Search()
        self.address = AddressSearch()
        self.medicines = MedicineSearch()
        self.ai = LocalAI() if enable_ai else None

    @cached_property
    def grids(self):
        return research_grids()

    @cached_property
    def statistics(self):
        return research_statistics()


def create_app(local_ai=False):
    public_ai = setting("NIGHTCARE_PUBLIC_AI") == "1"
    services = Services(local_ai or public_ai)
    search = services.search
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=20_000)
    app.json.ensure_ascii = False

    def browser_origin():
        return request.headers.get("Origin"), {
            f"http://{request.host}", f"https://{request.host}"
        }

    def active_ai():
        ai = services.ai
        if ai is None or not ai.key:
            return None
        if (public_ai and ai.provider == "groq") or (
            local_ai
            and request.remote_addr == "127.0.0.1"
            and request.host in ("localhost:8766", "127.0.0.1:8766")
        ):
            return ai
        return None

    @app.after_request
    def response_headers(response):
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(404)
    def not_found(_error):
        return jsonify(error=NOT_FOUND), 404

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="요청 크기를 확인해 주세요."), 413

    @app.get("/")
    def home():
        return send_from_directory(FRONTEND, "index.html")

    @app.get("/<path:asset>")
    def static_asset(asset):
        if asset.startswith("api/") or any(part.startswith(".") for part in asset.split("/")):
            return not_found(None)
        return send_from_directory(FRONTEND, asset)

    @app.get("/api/health")
    def health():
        return jsonify(status="ok", facilities=len(search.facilities))

    @app.get("/api/config")
    def config():
        ai = active_ai()
        return jsonify(region="성남시 수정구", chat="optional_ai" if ai else "rules",
                       ai_provider=ai.provider if ai else None, ai_model=ai.model if ai else None,
                       address_search=bool(services.address.key), drive=False, walk=True,
                       stats=search.stats, demo=search.map["demo"], store_products=STORE_PRODUCTS,
                       intent_categories=[entry["related_medicine_category"] for entry in INTENTS.values()
                                          if entry["related_medicine_category"]])

    @app.get("/api/facilities")
    def facilities():
        kind = request.args.get("type")
        return jsonify([row for row in search.facilities if kind is None or row["type"] == kind])

    @app.get("/api/facilities/<facility_id>")
    def facility(facility_id):
        row = search.by_id.get(facility_id)
        return jsonify(row) if row else not_found(None)

    @app.get("/api/facilities/open")
    def open_facilities():
        return jsonify(search.open_pharmacies())

    @app.get("/api/map")
    def site_map():
        return jsonify(search.map)

    @app.get("/api/research/layers")
    def layers():
        return jsonify(services.grids)

    @app.get("/api/research/statistics")
    def statistics():
        return jsonify(services.statistics)

    @app.post("/api/<path:operation>")
    def operation_api(operation):
        try:
            if request.mimetype != "application/json":
                raise ValueError("JSON 요청 형식을 확인해 주세요.")
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                raise ValueError("요청 형식을 확인해 주세요.")
            match operation:
                case "recommendations":
                    result = search.recommendations(data)
                case "routes":
                    result = search.recommendations(data, include_id=data["id"])
                case "chat":
                    result = chat_request(data)
                case "geocode":
                    return geocode_request(data)
                case "medicines":
                    origin, allowed_origins = browser_origin()
                    if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin not in allowed_origins):
                        return jsonify(error="NightCare 화면에서 의약품을 검색해 주세요."), 403
                    sources = services.medicines.search(data.get("query"))
                    if sources is None:
                        return jsonify(error="현재 공식 의약품 검색을 사용할 수 없어요. 제품 정보는 식품의약품안전처 의약품안전나라에서 확인할 수 있어요."), 503
                    result = {"sources": sources}
                case "map/point":
                    if "lat" in data:
                        lat, lon = float(data["lat"]), float(data["lon"])
                        point = search.locate({"origin": {"lat": lat, "lon": lon}})
                        x, y = point.x, point.y
                    else:
                        x, y = float(data["x"]), float(data["y"])
                        lon, lat = TO_LONLAT.transform(x, y, errcheck=True)
                    result = {"lat": lat, "lon": lon, "x": x, "y": y}
                case _:
                    return not_found(None)
            return jsonify(result)
        except AddressSearchError as error:
            return jsonify(error=str(error)), error.status
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, ProjError) as error:
            message = str(error) if type(error) is ValueError and not str(error).isascii() else "입력한 조건을 확인해 주세요."
            return jsonify(error=message), 400

    def chat_request(data):
        ai = active_ai()
        origin, allowed_origins = browser_origin()
        allowed = origin in allowed_origins and request.headers.get("Sec-Fetch-Site") == "same-origin"
        if not (ai and allowed and data.get("ai_opt_in") is True):
            return reply(search, data)
        message = data.get("message")
        if ai.provider == "groq" and (not isinstance(message, str) or not public_search_signals(message)):
            return reply(search, data)
        raw_history = data.get("ai_history")
        history = tuple(turn[:320] for turn in raw_history[-3:] if isinstance(turn, str) and turn.strip()) if isinstance(raw_history, list) else ()
        state = data.get("state") or {}
        context = role_context(data.get("profile"), state)
        description = " ".join(str(state.get(key) or "")[:500] for key in ("medicine", "symptoms"))
        intent = classify(description, state.get("intent_id"))
        context["searchSelection"] = {
            "purchaseIntent": intent["intent_id"] if intent else None,
            "medicineCategory": product_category(state.get("medicine")) or (
                intent["related_medicine_category"] if intent else None
            ),
            "travelMode": state.get("mode") if state.get("mode") in ("walk", "drive") else None,
            "routePreference": state.get("route_profile") if state.get("route_profile") in ROUTE_PROFILES else None,
            "originSelected": bool(data.get("origin")),
        }
        preferences_only = ai.provider in ("gemini", "groq")
        if preferences_only:
            context["searchSelection"].update(purpose=state.get("purpose"),
                                               facilityPreference=state.get("facility_preference"))
        result = reply(search, data, lambda message: ai.extract(
            message, history, intent["intent_id"] if intent else None, context, preferences_only=preferences_only
        ))
        context_turns = sum(bool(public_search_signals(turn)) for turn in history) if preferences_only else len(history)
        result["ai_context_turns"] = context_turns if result.get("ai_source") in ("ai", "fallback") else 0
        return result

    def geocode_request(data):
        query = " ".join(data.get("query", "").split())
        kind = data.get("kind")
        if kind in ("address", "landmark"):
            origin, allowed_origins = browser_origin()
            if request.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin not in allowed_origins):
                return jsonify(error="NightCare 화면에서 주소를 검색해 주세요."), 403
            return jsonify(services.address.find(query, landmark=kind == "landmark"))
        return jsonify([{"label": row["address"], "name": row["name"], "lat": row["lat"], "lon": row["lon"],
                         "x": row["x"], "y": row["y"]} for row in search.facilities
                        if len(query) >= 2 and (query in row["address"] or query in row["name"])][:10])

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--local-ai", action="store_true")
    args = parser.parse_args()
    if args.local_ai and (args.host != "127.0.0.1" or args.port != 8766):
        parser.error("--local-ai is supported only at 127.0.0.1:8766. Do not share this port.")
    app = create_app(local_ai=args.local_ai)
    print(f"NightCare AI · http://{args.host}:{args.port}", flush=True)
    serve(app, host=args.host, port=args.port, threads=4, max_request_body_size=20_000)
