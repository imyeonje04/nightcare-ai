import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from pyproj import Transformer
from shapely.geometry import mapping, shape
from shapely.ops import transform, unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from network_qa import gpkg_geom

TO_XY = Transformer.from_crs(4326, 5179, always_xy=True)
TO_LONLAT = Transformer.from_crs(5179, 4326, always_xy=True)
ACCESS = ROOT / "results" / "accessibility"
WEB_DATA = next((ROOT / name for name in ("웹연동데이터", "웹연동_데이터") if (ROOT / name).is_dir()),
                ROOT / "웹연동데이터")
CATEGORIES = {"pharmacy": "pharmacy", "public_night_pharmacy": "night",
              "other_late_pharmacy": "other", "medicine_store": "store"}


def data_file(name):
    return json.loads((WEB_DATA / name).read_text(encoding="utf-8-sig"))


def load_layer(path, name):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        metadata = connection.execute(
            "SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = ?", (name,)
        ).fetchone()
        if not metadata or metadata["srs_id"] != 5179:
            raise ValueError(f"EPSG:5179 연구 레이어를 확인해 주세요. {name}")
        table = '"' + name.replace('"', '""') + '"'
        result = [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY fid")]
    for row in result:
        row["geometry"] = gpkg_geom(row.pop("geom"))
    return result


def xy_record(x, y):
    lon, lat = TO_LONLAT.transform(x, y)
    return {"x": round(x, 2), "y": round(y, 2), "lat": round(lat, 7), "lon": round(lon, 7)}


def facility_catalog(features):
    records = []
    for feature in features:
        source = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"]
        x, y = TO_XY.transform(lon, lat, errcheck=True)
        official = source.get("public_night_designation_confirmed_2026", False)
        start, end = (source.get("public_night_schedule_" + key + "_min") for key in ("start", "end"))
        hours = [f"{minute // 60 % 24:02d}:{minute % 60:02d}" for minute in (start, end)] if official else None
        records.append({
            "id": source["facility_id"], "name": source["facility_name"],
            "address": source.get("address") or "주소 미확인", "phone": source.get("phone"),
            "type": CATEGORIES[source["facility_category"]], "hours": hours,
            "opening_schedule": source.get("opening_schedule"), "public_night": official,
            "night_from": source.get("public_night_schedule_valid_from"),
            "night_to": source.get("public_night_schedule_valid_to"),
            "night_source": source.get("public_night_schedule_source"),
            "schedule_conflict": source.get("schedule_conflict_requires_confirmation", False),
            "hours_verified": False,
            "source": source.get("data_source"), "reference": source.get("data_reference_date"),
            "registration": source.get("registration_status"), "stock": None,
            "registration_pending": source.get("registration_pending", False),
            "coordinate_review": source.get("coordinate_review_required", False),
            "coordinate_status": source.get("network_coordinate_eligibility_basis"),
            "network_status": source.get("network_validation_status"),
            "snap_distance": source.get("network_snap_distance_m"),
            "x": x, "y": y, "lat": lat, "lon": lon,
        })
    if len(records) != len({record["id"] for record in records}):
        raise ValueError("최종 시설 ID가 중복되어 있습니다.")
    return records, {"total": len(records), "counts": dict(Counter(r["type"] for r in records)),
                     "coordinate_review": sum(r["coordinate_review"] for r in records)}


def metric_road_lengths():
    name = "07_walking_network.gpkg"
    file = WEB_DATA / name
    archive = ROOT / "다모은거gpkg파일.zip"
    if file.is_file():
        return {str(r["osm_id"]): r["geometry"].length for r in load_layer(file, "walking_network")}
    if archive.is_file():
        with ZipFile(archive) as package, closing(sqlite3.connect(":memory:")) as db:
            if name not in package.namelist():
                return {}
            db.deserialize(package.read(name))
            if db.execute("SELECT srs_id FROM gpkg_geometry_columns WHERE table_name='walking_network'").fetchone() != (5179,):
                raise ValueError("보행도로 GeoPackage의 좌표계를 확인해 주세요.")
            return {str(osm_id): gpkg_geom(blob).length for osm_id, blob in
                    db.execute('SELECT osm_id, geom FROM walking_network')}
    return {}


def spatial_data():
    def project(feature):
        return transform(TO_XY.transform, shape(feature["geometry"]))

    districts = [(f["properties"]["ADM_NM"], project(f))
                 for f in data_file("06_study_boundary.geojson")["features"]]
    features = data_file("07_walking_network.geojson")["features"]
    road_lines = []
    for feature in features:
        road = project(feature).simplify(2)
        for line in (road.geoms if road.geom_type == "MultiLineString" else [road]):
            road_lines.append([[round(x), round(y)] for x, y, *_ in line.coords])
    return {
        "bounds": unary_union([geometry for _, geometry in districts]).bounds,
        "demo": {r["name"]: {**xy_record(r["x"], r["y"]), "node": r["node"]}
                 for r in data_file("22_network_validation.json")["origins"]},
        "roads": road_lines, "districts": [{"name": name, "geometry": mapping(geometry.simplify(3))}
                                           for name, geometry in districts],
    }, features


def research_statistics():
    keys = ("store_count", "pharmacy_count", "night_count")
    statistics = [f["properties"] for f in data_file("05_facility_statistics.geojson")["features"]]
    if not all(all(row.get(k) is not None for k in keys) for row in statistics):
        raise ValueError("연구용 행정동 집계 속성을 확인해 주세요.")
    return [{"name": row["ADM_NM"], "reference": row["BASE_DATE"], **{k: int(row[k]) for k in keys}}
            for row in statistics]


def research_grids():
    metrics = {
        r["gid"]: r for r in load_layer(
            ACCESS / "accessibility_preliminary.gpkg", "accessibility_75m_provisional"
        )
    }
    display = ROOT / "results" / "grid_boundary_audit" / "corrected" / "final_visualization"
    cells = load_layer(display / "display_clipped_grids.gpkg", "presentation_grids_all617")
    return [
        {"id": cell["gid"], "geometry": mapping(cell["geometry"]),
         "elderly": cell["Pop_elderly"], **{k: metrics[cell["gid"]][k] for k in ("Y_day", "Y_night", "gap")}}
        for cell in cells if cell["geometry"] is not None
    ]
