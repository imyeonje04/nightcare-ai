"""Build the NightCare store registry from a local-government licensing CSV."""

import argparse
import csv
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

from pyproj import Transformer

DATA = Path(__file__).resolve().parents[1] / "웹연동데이터"
DISTRICT = re.compile(r"^경기(?:도)?\s+성남시\s+수정구(?:\s|$)")
PROJECTION = Transformer.from_crs(5174, 4326, always_xy=True)


def normalize(value):
    return re.sub(r"[^a-z0-9가-힣]", "", unicodedata.normalize("NFKC", value).lower())


def name_key(value):
    value = re.sub(r"주식회사|\(주\)", "", value)
    value = re.sub(r"지에스\s*\(gs\)|지에스", "gs", value, flags=re.I)
    value = re.sub(r"씨유\s*\(cu\)|씨유", "cu", value, flags=re.I)
    return normalize(value).replace("gs25gs25", "gs25").replace("cucu", "cu")


def building_key(address):
    return normalize(re.split(r"[,\(]", address, maxsplit=1)[0])


def active_stores(path):
    with path.open(encoding="cp949", newline="") as file:
        return [
            row for row in csv.DictReader(file)
            if row["영업상태명"].strip() == "영업/정상" and row["상세영업상태명"].strip() == "영업중"
            and not any(row[key].strip() for key in ("폐업일자", "인허가취소일자"))
            and any(DISTRICT.match(row[key].strip()) for key in ("도로명주소", "지번주소"))
        ]


def build(path, checked_on):
    original = json.loads((DATA / "19_facilities_routing_ready.geojson").read_text(encoding="utf-8-sig"))
    existing = {}
    for feature in original["features"]:
        props = feature["properties"]
        if props["facility_type"] == "medicine_store":
            key = name_key(props["name"]), building_key(props["address"])
            existing.setdefault(key, []).append(props)

    rows = active_stores(path)
    if not rows:
        raise ValueError("수정구의 영업 중 등록 판매점을 찾지 못했습니다.")
    unique = {}
    for row in sorted(rows, key=lambda item: (len(item["도로명주소"]), item["최종수정시점"]), reverse=True):
        address = row["도로명주소"].strip() or row["지번주소"].strip()
        # If a row has no unit, keep the more complete registration in the
        # same building. Two distinct explicit units can be separate locations.
        key = name_key(row["사업장명"]), building_key(address)
        units = unique.setdefault(key, {})
        detail = normalize(re.split(r"\(", address, maxsplit=1)[0].partition(",")[2])
        if detail:
            units.pop("", None)
            units.setdefault(detail, (row, address))
        elif not units:
            units.setdefault(detail, (row, address))

    stores, unlocated = [], []
    used = set()
    for key, units in unique.items():
        for row, address in units.values():
            matches = existing.get(key, [])
            if len(matches) > 1:
                matches = [item for item in matches if normalize(item["address"]) == normalize(address)]
            prior = matches[0] if len(matches) == 1 else None
            ident = prior["facility_id"] if prior else ""
            if not ident or ident in used:
                ident = "STORE-CSV-" + re.sub(r"[^0-9A-Za-z]", "", row["관리번호"])
            if ident in used:
                raise ValueError(f"중복 판매점 ID: {ident}")
            used.add(ident)
            record = {"facility_id": ident, "name": row["사업장명"].strip(), "address": address}
            phone = row["전화번호"].strip()
            if re.fullmatch(r"(?:0[2-6][0-9]?|070)-[0-9]{3,4}-[0-9]{4}", phone):
                record["phone"] = phone
            try:
                lon, lat = PROJECTION.transform(float(row["좌표정보(X)"]), float(row["좌표정보(Y)"]), errcheck=True)
            except (ValueError, RuntimeError):
                lon, lat = 0, 0
            if 127.0 < lon < 127.3 and 37.3 < lat < 37.6:
                record["coordinates"] = [round(lon, 8), round(lat, 8)]
            elif not prior or ident != prior["facility_id"]:
                unlocated.append(record)
                continue
            stores.append(record)

    return {
        "checked_on": checked_on,
        "latest_record_update": max(row["최종수정시점"] for row in rows)[:10],
        "listed_count": len(rows),
        "duplicate_count": len(rows) - len(stores) - len(unlocated),
        "stores": sorted(stores, key=lambda item: item["facility_id"]),
        "unlocated": unlocated,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--checked-on", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    registry = build(args.csv, args.checked_on.isoformat())
    (DATA / "30_store_registry.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"{registry['listed_count']} active records, {len(registry['stores'])} mapped, "
          f"{len(registry['unlocated'])} without a usable position")
