"""Save service credentials locally without displaying entered keys."""

import re
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile

from ai import PROVIDERS
from settings import SETTINGS_FILE, saved_settings


def save(values):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=SETTINGS_FILE.parent, delete=False) as output:
        output.writelines(f"{name}={value}\n" for name, value in sorted(values.items()))
    pending = Path(output.name)
    try:
        pending.replace(SETTINGS_FILE)
    finally:
        pending.unlink(missing_ok=True)


def main():
    values = saved_settings()
    print("1. 카카오 도로명주소 검색\n2. 생성형 AI 챗봇\n3. 식약처 공식 의약품 정보")
    choice = input("설정할 기능 [1/2/3]: ").strip()
    if choice == "1":
        key_name = "KAKAO_REST_API_KEY"
    elif choice == "2":
        provider = input("AI 제공업체 [gemini / groq / xai / openai / ollama]: ").strip().lower()
        if provider not in PROVIDERS:
            print("지원하는 제공업체를 선택해 주세요.")
            return
        _, key_name, default_model, _ = PROVIDERS[provider]
        model = default_model if provider == "gemini" else input(f"모델 [기본값 {default_model}]: ").strip() or default_model
        if provider == "gemini":
            print(f"모델: {model}. 결제가 활성화되지 않은 무료 Google AI Studio 프로젝트의 키를 사용해 주세요.")
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", model):
            print("모델 ID 형식을 확인해 주세요.")
            return
        values.update(NIGHTCARE_AI_PROVIDER=provider, NIGHTCARE_AI_MODEL=model)
    elif choice == "3":
        key_name = "MFDS_SERVICE_KEY"
        print("공공데이터포털 일반 인증키(Decoding)를 입력해 주세요.")
    else:
        return
    key = getpass("REST API 키 (입력 내용 숨김): ").strip()
    if not re.fullmatch(r"[A-Za-z0-9._+/-]{12,512}={0,2}", key):
        print("키 형식을 확인해 주세요. 변경 사항을 저장하지 않았어요.")
        return
    values[key_name] = key
    save(values)
    print("현재 Windows 사용자 폴더에 저장했어요.")
    if choice == "2":
        print("챗봇용 서버는 --local-ai로 실행해 주세요.")


if __name__ == "__main__":
    main()
