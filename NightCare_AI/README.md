# NightCare AI

성남시 수정구의 주간·야간 약국과 안전상비의약품 등록 판매점을 안내하는 캡스톤 웹 서비스입니다. 단계별 맞춤 검색과 대화형 검색은 같은 시설 데이터, 보행 그래프와 추천 엔진을 사용합니다.

## Windows 실행과 종료

1. Python 3.11 이상이 설치된 PC에서 이 폴더와 상위 연구 폴더를 함께 둡니다. 기존 가상환경이 없으면 실행 스크립트가 만들고 필요한 패키지를 설치합니다.
2. **start-nightcare.cmd**를 더블클릭하고 브라우저에서 [로컬 웹](http://127.0.0.1:8765/)을 엽니다.
3. 닫으려면 실행 창에서 **Ctrl+C**를 누릅니다. 이미 8765번 포트에 NightCare가 실행 중이면 기존 주소를 열면 됩니다.

PowerShell에서 직접 실행할 때는 캡스톤 루트에서 아래 명령을 사용합니다.

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 NightCare_AI\backend\server.py
~~~

휴대폰에 HTTPS로 열려면 Cloudflare Quick Tunnel로 같은 8765번 포트를 연결합니다. [Cloudflare Quick Tunnel 사용법](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

~~~powershell
cloudflared tunnel --protocol http2 --url http://127.0.0.1:8765
~~~

터널에 표시된 임시 주소를 휴대폰에서 엽니다. 터널 창에서 **Ctrl+C**를 누르면 공유가 종료됩니다. 링크로 접속한 사용자에게 공개되며 해당 요청은 Cloudflare를 통해 전달됩니다. HTTP LAN 주소에서 휴대폰 GPS 권한이 제공되지 않는 브라우저는 지도 선택 또는 주소 검색을 이용할 수 있습니다.

## Render 배포

1. 캡스톤 루트의 Git 저장소를 GitHub 비공개 저장소에 연결해 `main` 브랜치를 올립니다. 루트의 `.gitignore`가 NightCare 실행 및 테스트에 필요한 파일을 지정합니다.
2. Render에서 New → Blueprint를 선택하고 저장소를 연결합니다. 루트의 `render.yaml`을 사용하면 무료 Python 웹 서비스와 `/api/health` 헬스 체크가 적용됩니다.
3. 기존 Render 서비스의 **Environment**에서 `KAKAO_REST_API_KEY`(주소·장소 검색), `MFDS_SERVICE_KEY`(공식 의약품 정보 조회)를 등록합니다. 기본 검색은 별도 AI 키 없이 작동합니다. GroqCloud를 활성화하려면 Free 플랜 조직에서 발급한 키를 `GROQ_API_KEY`로 저장하고, `NIGHTCARE_PUBLIC_AI=1`을 설정합니다. Blueprint의 제공업체는 `groq`, 모델은 `openai/gpt-oss-20b`입니다. GroqCloud에는 동의한 요청의 검색 조건만 전달합니다.
4. 배포가 완료되면 Render의 HTTPS 주소에서 홈과 `/api/health`를 확인합니다. 이후 `main`에 반영한 수정은 같은 주소에 자동 배포됩니다.

[Render Blueprint 설정](https://render.com/docs/infrastructure-as-code) · [Render 비밀 환경변수 설정](https://render.com/docs/configure-environment-variables)

### 도로명주소로 출발 위치 설정

단계별·대화형 검색의 **출발 위치 → 주소 검색**에서 도로명과 건물번호를 입력합니다. 검색 버튼을 누르면 입력한 주소를 카카오 로컬 API로 보내 좌표를 조회합니다. 주소가 확인되면 해당 좌표에서 출발하는 도보 경로를 계산합니다.

[카카오맵을 활성화한 앱](https://developers.kakao.com/docs/ko/kakaomap/common)의 REST API 키를 다음 메뉴에서 한 번 저장합니다. `1`은 카카오 주소 검색, `2`는 Groq 등 생성형 AI입니다. 키 입력은 화면에 표시되지 않습니다.

~~~powershell
.\NightCare_AI\start-nightcare.cmd --setup
~~~

설정 파일은 현재 Windows 사용자 폴더의 `%LOCALAPPDATA%\NightCare\.env`에 저장합니다. 파일에는 키 값이 있으므로 공유 자료에 포함하지 마세요. 기존 프로세스 환경변수는 저장한 설정보다 우선합니다. 주소 검색은 요청할 때 저장한 값을 읽으므로 같은 서버에서 바로 다시 검색할 수 있습니다. 챗봇은 `start-nightcare.cmd --local-ai`를 실행해 8766에서 사용합니다. 설정을 바꾸면 이 챗봇 서버를 다시 실행하세요.

NightCare 화면의 도보 경로는 기존 보행 데이터로 계산합니다. [카카오맵 길찾기 링크](https://apis.map.kakao.com/web/guide/#routeurl)를 열면 출발지와 목적지 좌표, 검색에서 선택한 이동수단(도보 또는 자동차)을 넘깁니다.

‘편한 길’은 보행 속성과 함께 성남 5m DEM에서 추출한 구간별 경사를 고려합니다. 도보 경로에서 누적 상승·하강 추정치와 경사를 확인하지 못한 보행 구간의 길이를 표시합니다. 육교·지하통로·계단은 지형 자료로 높이를 계산하지 않습니다.

고도 데이터는 `웹연동데이터/29_walk_elevation.csv`에서 읽습니다. 보행 그래프나 DEM을 갱신할 때는 Pillow를 설치한 분석 환경에서 `python scripts/build_walk_elevation.py <dem.zip 경로>`를 실행해 CSV를 다시 생성합니다.

## 최종 서비스 데이터

| 자료 | 쓰임 |
| --- | --- |
| 19_facilities_routing_ready.geojson | 시설 365곳, 요일별 운영시간, 출처와 기준일, 좌표 검토 및 연결 상태 |
| 20_walking_network_graph.graphml | EPSG:5179 다중 보행 그래프와 실제 경로 계산 |
| 24_recommendation_engine.py | 운영시간·접근성·판매 범위를 함께 평가하는 공통 추천 엔진 및 경로 비교 확장 |
| 13_safety_medicines.json | 지정 품목명과 구매 조건 |
| 06_study_boundary.geojson | 태평1~4동·복정동 경계 |
| 07_walking_network.geojson | 지도 도로와 편한 길 가중치에 쓰이는 OSM 속성 |
| 07_walking_network.gpkg | 묶음 ZIP 안의 EPSG:5179 도로 데이터. 통계용 도로 길이 확인 |
| 22_network_validation.json | 발표용 대표 출발점 다섯 곳 |
| 05_facility_statistics.geojson | 연구 화면의 행정동별 약국·공공심야약국·판매점 집계 |

일반약국 144곳, 공공심야약국 4곳, 기타 야간 운영 약국 4곳, 지도에 표시하는 안전상비의약품 판매점 대조 목록 191곳입니다. 새 상호의 판매 등록 확인 대기 5곳은 지도에서 상태를 표시하며, 구매처 추천에는 등록을 확인한 186곳을 사용합니다. 2026-12-02 약국 API 자료를 사용합니다. 기존 연구의 148개 기준과 서비스 약국 152개 기준은 별도로 표기합니다. 연구 격자 617개와 QGIS 가공 자료는 기존 파일을 읽습니다.

판매점은 [행정안전부 안전상비의약품 판매업소 인허가 CSV](https://www.data.go.kr/data/15045034/fileData.do)에서 수정구의 영업/정상·영업중이고 폐업일과 허가취소일이 없는 건을 추린 `30_store_registry.json`을 사용합니다. 등록 215건 중 같은 점포의 중복 2건을 합쳤습니다. 원본의 EPSG:5174 좌표는 위도·경도로 변환합니다. 원본에 좌표가 없는 5곳은 같은 점포의 기존 경기데이터드림 좌표를 사용합니다. 새 핀이나 달라진 핀의 도보 연결은 기존 보행망에서 다시 구성합니다.

새 CSV를 받으면 `python scripts/build_store_registry.py <CSV 경로> --checked-on YYYY-MM-DD`로 배포 데이터를 갱신합니다. 이때 공개 목록의 날짜는 자료에 있는 개별 등록 건의 최신 수정일과 구분해 기록합니다.

`31_store_map_review.json`은 2026-12-10 지도 대조 결과입니다. 등록 데이터의 ID, 상호, 주소가 일치하는 점포에 폐업·영업종료 제외와 상호변경을 적용합니다. 변경된 상호의 판매 등록은 성남시 보건소 공개 목록과 주소를 대조했습니다.

### 운영시간과 이동경로

- 예상 도착시각을 요일·공휴일·자정을 넘기는 운영시간표에 대조합니다. 한국 공휴일은 [holidays 한국 달력](https://github.com/vacanza/holidays)에서 읽습니다. 뒤늦게 지정되는 임시 공휴일을 반영하려면 패키지와 자료를 갱신합니다.
- 산성메디칼약국의 API 시간표와 성남시 공식 공공심야 시간 불일치를 상세에 표시합니다. 2026 공공심야 지정 기간이 끝나면 해당 공식 야간 시간표를 적용하지 않습니다.
- 판매점은 등록 기준상 24시간 운영 대상입니다. 실제 영업이나 재고 확인 정보는 제공하지 않습니다. 처방전은 약국만 검색합니다.
- GPS 또는 지도에서 선택한 점에서 75m 내 지상 보행로의 가장 가까운 구간에 연결해 도보 경로를 계산합니다. 지도 점선은 출발점·시설과 보행망을 잇는 추정 연결입니다. 좌표 검토 대상 11곳은 시설 지도에서 조회할 수 있습니다. 대표 출발지 기준 312곳의 연결 가능 통계는 개별 출발 위치의 경로를 보장하지 않습니다.
- 지원 경로는 가장 빠른 길, 지도에 표기된 계단 회피, 보도·경사·노면 표기를 반영한 편한 길입니다. 자동차는 위치와 참고 직선거리만 제공합니다. 보도와 경사의 현장 확인 및 실시간 도로 통제는 제공하지 않습니다.

### 대화형 검색과 생성형 AI

기본 대화 검색은 서버에서 자연어 조건을 추출합니다. 확인한 출발 위치, 구매 조건, 출발 시각 및 이동 조건으로 단계별 검색과 같은 추천 엔진을 실행합니다. 응급 표현을 인식하면 119 안내를 먼저 제공합니다.

OpenAI를 선택적으로 쓰려면 **본인 PC에서만** 환경 변수 OPENAI_API_KEY를 설정하고 별도 포트 8766으로 실행합니다. 필요하면 NIGHTCARE_AI_MODEL 환경 변수로 모델을 설정합니다. 키는 서버 환경 변수로만 읽습니다. [OpenAI API 빠른 시작](https://developers.openai.com/api/docs/quickstart).

~~~powershell
.\NightCare_AI\start-nightcare.cmd --local-ai
~~~

Ollama Cloud 키를 쓰려면 PowerShell에서 아래처럼 실행합니다. 모델 기본값은 API용 `gemma4:31b`입니다. [Ollama Cloud 키 문서](https://docs.ollama.com/cloud/api).

```powershell
$env:NIGHTCARE_AI_PROVIDER = 'ollama'
$key = Read-Host 'Ollama Cloud API 키' -AsSecureString
$env:OLLAMA_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
& 'C:\캡스톤1\NightCare_AI\start-nightcare.cmd' --local-ai
```

xAI Grok 키를 쓰려면 PowerShell에서 아래처럼 실행합니다. 기본 모델은 `grok-4.20-0309-non-reasoning`입니다. [xAI API 콘솔](https://console.x.ai/).

```powershell
$env:NIGHTCARE_AI_PROVIDER = 'xai'
$key = Read-Host 'xAI API 키' -AsSecureString
$env:XAI_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
& 'C:\캡스톤1\NightCare_AI\start-nightcare.cmd' --local-ai
```

GroqCloud 무료 플랜을 쓰려면 무료 조직의 키를 발급받아 아래처럼 실행합니다. 기본 모델은 `openai/gpt-oss-20b`입니다. [GroqCloud API 키](https://console.groq.com/keys) · [무료 플랜 한도](https://console.groq.com/docs/rate-limits).

```powershell
$env:NIGHTCARE_AI_PROVIDER = 'groq'
$env:NIGHTCARE_AI_MODEL = 'openai/gpt-oss-20b'
$key = Read-Host 'GroqCloud API 키' -AsSecureString
$env:GROQ_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password.Trim()
& 'C:\캡스톤1\NightCare_AI\start-nightcare.cmd' --local-ai
```

Gemini는 [Google AI Studio](https://aistudio.google.com/api-keys)에서 **결제를 활성화하지 않은 무료 프로젝트**의 키를 발급받고, `start-nightcare.cmd --setup`에서 `2` → `gemini`를 선택해 숨김 입력란에 넣습니다. 저장 위치는 `%LOCALAPPDATA%\NightCare\.env`이고 설정 이름은 `NIGHTCARE_AI_PROVIDER=gemini`, `NIGHTCARE_AI_MODEL=gemini-3.1-flash-lite`, `GEMINI_API_KEY`입니다. 프로세스 환경변수가 저장 파일보다 우선하며, 모델은 Gemini 3.1 Flash-Lite로 고정됩니다. [공식 무료 요금](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite#pricing)

[로컬 AI 대화 화면](http://127.0.0.1:8766/#chat)에서 동의하면 Gemini에는 이동수단과 경로·시설 선호를 표현한 정해진 값만 전달합니다. 증상이나 구매 의약품, 이름, 연령, 주소, 좌표와 메시지 원문은 NightCare 서버에서만 처리합니다. Gemini 함수 호출의 인자도 서버가 검증한 뒤 기존 추천 흐름에 적용합니다. 프로세스당 1분 4회, 24시간 15회로 제한하고 Google에서 429를 반환하면 서버가 잠시 새 요청을 보류합니다. Google 프로젝트의 사용 한도와 결제 상태는 AI Studio에서 관리합니다.

다른 제공업체를 명시적으로 선택하면 동의한 현재 메시지와 최근 메시지 최대 3개로 검색 조건을 추출하는 기존 방식을 사용합니다. 공개 8765번 포트에서는 기본 검색을 사용합니다. 채팅 화면과 `/api/chat`의 `ai_source`로 모델 응답, 규칙 처리, 모델 오류 후 기본 처리, 안전 규칙 우선 처리를 구분할 수 있습니다.

증상 분류와 일반의약품 정보는 `웹연동데이터/27_symptom_intent_mapping.json`에서 읽습니다. 위험 표현과 안전 확인 문구는 `28_emergency_safety_rules.json`에서 관리합니다. 제품 정보는 허가사항을 확인한 항목만 표시하며 분류표와 위험 규칙에는 전문가 검토 대기 상태를 표시합니다.

### 시연과 테스트

홈의 **시연 모드**에서 태평1~4동 또는 복정동과 날짜·시각을 고릅니다. 14:00에는 주간 약국, 22:00 이후에는 공공심야 운영시간을 확인할 수 있습니다. 판매점 예시는 타이레놀정 500mg과 12세 이상 구매자, 처방전 예시는 처방전 조제 목적을 사용합니다. 두 검색 모두 일반 1.2m/s와 느린 보행 0.7m/s의 예상 시간을 비교할 수 있습니다.

~~~powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s NightCare_AI/tests -v
~~~

STEP 8은 원본 40개 케이스의 시설 ID, 거리와 두 보행속도 시간을 다시 계산하고 웹 백엔드가 반환하는 지도 경로와 대조합니다. STEP 9는 원본 러너로 72개 케이스를 재실행합니다. 테스트 결과 CSV는 임시 폴더에만 작성합니다. 웹 테스트는 같은 조건의 두 검색 방식, 주·야간, 자정과 공휴일, 좌표 검토, 판매점 구매 조건, 도보 경로 비교를 추가로 검사합니다.
