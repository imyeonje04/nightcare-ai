"""Server-side gateway for the MFDS product name search APIs."""

import json
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from threading import Lock
from time import monotonic
from urllib.parse import unquote, urlencode
from urllib.request import urlopen

from settings import setting


BASE_URL = "https://apis.data.go.kr/1471000/"
CATALOGS = (
    ("15075057", "e약은요", "DrbEasyDrugInfoService/getDrbEasyDrugList",
     "itemName", "itemName", "entpName"),
    ("15095677", "의약품 제품 허가정보", "DrugPrdtPrmsnInfoService08/getDrugPrdtPrmsnInq08",
     "item_name", "ITEM_NAME", "ENTP_NAME"),
    ("15097208", "안전상비의약품 정보", "SafeStadDrugService/getSafeStadDrugInq",
     "PRDLST_NM", "PRDLST_NM", "BSSH_NM"),
)


def plain_text(value):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())


class MedicineSearch:
    def __init__(self):
        self.key = unquote(setting("MFDS_SERVICE_KEY").strip())
        self.cache = OrderedDict()
        self.lock = Lock()

    def search(self, query):
        query = " ".join(query.split()) if isinstance(query, str) else ""
        if not 2 <= len(query) <= 60 or not re.fullmatch(r"[\w ()·.+/%-]+", query):
            raise ValueError("제품명만 2~60자로 입력해 주세요.")
        with self.lock:
            cached = self.cache.get(query.casefold())
            if cached and cached[0] > monotonic():
                return cached[1]
            if not self.key:
                return None
            if not hasattr(self, "executor"):
                self.executor = ThreadPoolExecutor(max_workers=3)
        results = list(self.executor.map(lambda catalog: self.fetch(catalog, query), CATALOGS))
        with self.lock:
            self.cache[query.casefold()] = (
                monotonic() + (300 if any(row["error"] for row in results) else 3600), results
            )
            self.cache.move_to_end(query.casefold())
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
        return results

    def fetch(self, catalog, query):
        catalog_id, title, endpoint, parameter, name_field, maker_field = catalog
        source = {"name": title, "url": f"https://www.data.go.kr/data/{catalog_id}/openapi.do",
                  "error": False, "items": []}
        params = {"serviceKey": self.key, "pageNo": 1, "numOfRows": 6, "type": "json",
                  parameter: query}
        try:
            with urlopen(BASE_URL + endpoint + "?" + urlencode(params), timeout=5) as response:
                payload = json.loads(response.read(600_000))
            code = str(payload["header"]["resultCode"])
            if code == "03":
                return source
            if code not in ("00", "0"):
                raise ValueError("MFDS request rejected")
            items = (payload.get("body") or {}).get("items") or []
            if isinstance(items, dict):
                items = items.get("item", [])
            if isinstance(items, dict):
                items = [items]
            source["items"] = [
                {"name": plain_text(row[name_field]), "maker": plain_text(row.get(maker_field)),
                 "classification": plain_text(row.get("SPCLTY_PBLC")),
                 "purpose": plain_text(row.get("efcyQesitm")),
                 "caution": plain_text(row.get("atpnQesitm"))}
                for row in items if isinstance(row, dict) and row.get(name_field)
            ]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            source["error"] = True
        return source
