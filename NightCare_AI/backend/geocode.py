import json
from collections import deque
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from catalog import TO_XY
from settings import setting


class AddressSearchError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


class AddressSearch:
    def __init__(self):
        self.calls = deque()
        self.lock = Lock()

    @property
    def key(self):
        return setting("KAKAO_REST_API_KEY").strip()

    def find(self, query, landmark=False):
        if not 2 <= len(query) <= 120:
            raise ValueError("도로명과 건물번호를 입력해 주세요.")
        key = self.key
        if not key:
            raise AddressSearchError("도로명주소 검색이 아직 연결되지 않았어요. 시설 이름이나 지도로 출발점을 지정할 수 있어요.")
        with self.lock:
            now = monotonic()
            while self.calls and now - self.calls[0] >= 60:
                self.calls.popleft()
            if len(self.calls) >= 30:
                raise AddressSearchError("주소 검색 요청이 많아요. 잠시 후 다시 시도해 주세요.", 429)
            self.calls.append(now)

        params = {"query": query, "size": 10}
        endpoint = "keyword" if landmark else "address"
        if landmark:
            params.update(x=127.131, y=37.447, radius=10000)
        request = Request(f"https://dapi.kakao.com/v2/local/search/{endpoint}.json?{urlencode(params)}")
        request.add_unredirected_header("Authorization", f"KakaoAK {key}")
        try:
            with urlopen(request, timeout=6) as response:
                documents = json.load(response)["documents"]
            if not isinstance(documents, list):
                raise ValueError("Missing address results")
        except HTTPError as error:
            if error.code in (401, 403):
                message = "카카오 주소 검색 연결을 확인해 주세요. 시설 이름이나 지도로 출발점을 지정할 수 있어요."
            elif error.code == 429:
                message = "카카오 주소 검색 한도에 도달했어요. 잠시 후 다시 시도해 주세요."
            else:
                message = "주소 검색에 실패했어요. 잠시 후 다시 시도해 주세요."
            raise AddressSearchError(message, 502) from None
        except (URLError, TimeoutError, ValueError, KeyError, TypeError):
            raise AddressSearchError("주소 검색 응답을 받지 못했어요. 잠시 후 다시 시도해 주세요.", 502) from None

        results = []
        for document in documents:
            road = document.get("road_address") or {}
            label = road.get("address_name") or document.get("road_address_name") or document.get("address_name")
            if not label:
                continue
            coords = road if road.get("x") and road.get("y") else document
            try:
                lon, lat = float(coords["x"]), float(coords["y"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                continue
            x, y = TO_XY.transform(lon, lat, errcheck=True)
            results.append({"label": label, "name": document.get("place_name") or road.get("building_name") or "",
                            "lat": lat, "lon": lon, "x": x, "y": y})
        return results
