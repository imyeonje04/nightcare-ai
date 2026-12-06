import re
from datetime import datetime, timedelta

from ai import AIUnavailable

from purchase_intents import COUNSEL, INTENTS, RULES, SAFETY_CHECK, classify, emergency, needs_counsel, normalize, product_category
from search import STORE_PRODUCTS, parse_time
from user_profile import apply_profile


def medicine_pattern(names):
    return "|".join(r"\s*".join(map(re.escape, "".join(name.split()))) for name in names)

EXACT_MEDICINE = re.compile(medicine_pattern(STORE_PRODUCTS), re.IGNORECASE)
MEDICINE_WORDS = re.compile(r"타이레놀\s*(?:콜드|이알)\S*|타이레놀|항생제|수면제|상비약", re.IGNORECASE)
LOCATION_HINT = re.compile(r"태평[1-4]?동|복정동|수진[12]?동|신흥[1-3]?동|창곡동|산성동|양지동")
STORE_MENTION = re.compile(r"편의점|안전상비.{0,8}판매점|등록\s*판매점")
BUYER = r"(?:구매자|구매하는\s*사람|구매하실\s*분|사는\s*사람)\s*(?:는|이|은|가)?\s*"
ELEMENTARY = r"(?:초등학생|초등학교\s*(?:재)?학생|초딩)"
BUYER_GRADE = re.compile(BUYER + r"(?:만\s*)?(?:\d{1,3}\s*(?:세|살)(?:이고|인|,)?\s*)?" + ELEMENTARY)
UNKNOWN_PRODUCT = re.compile(r"(?:약\s*이름|제품명|품목명).{0,10}모르")
MEDICINE_FOLLOWUP = re.compile(r"약\s*(?:을\s*)?(?:먹어야|복용해야|먹고\s*싶|필요해)")
REFER_PHARMACY = re.compile(r"(?:그|거기|아까|방금|추천한)\s*(?:나온\s*)?약국|그곳")
FACILITY_TYPES = {
    "night": r"공공\s*심야\s*약국",
    "other": r"기타\s*야간(?:\s*운영)?\s*약국",
    "pharmacy": r"일반\s*약국",
}


def departure_in_message(message):
    now = parse_time(None)
    if match := re.search(r"(\d{1,3})\s*분\s*(?:후|뒤)", message):
        return (now + timedelta(minutes=int(match[1]))).isoformat()
    if match := re.search(r"(한|두|\d{1,2})\s*시간\s*(?:후|뒤)", message):
        hours = {"한": 1, "두": 2}.get(match[1], match[1])
        return (now + timedelta(hours=int(hours))).isoformat()
    if match := re.search(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", message):
        return parse_time(match[0]).isoformat()
    if match := re.search(r"(?:(오전|오후|저녁|밤|새벽|낮)\s*)?(\d{1,2})\s*(?:시\s*(?:(\d{1,2})\s*분|(반))?|:(\d{2}))", message):
        period, hour, minute, half, colon_minute = match.groups()
        hour = int(hour)
        if period in ("오후", "저녁", "밤", "낮") and hour < 12:
            hour += 12
        elif period in ("오전", "새벽") and hour == 12:
            hour = 0
        if date := re.search(r"(\d{1,2})월\s*(\d{1,2})일", message):
            day = datetime(now.year, int(date[1]), int(date[2]), tzinfo=now.tzinfo)
        else:
            day = now + timedelta(days=2 if "모레" in message else int("내일" in message))
        return day.replace(hour=hour, minute=int(minute or colon_minute or (30 if half else 0)),
                           second=0, microsecond=0).isoformat()
    return None


def reply(search, data, extract=None):
    message = str(data.get("message", ""))[:1000].strip()
    if not message:
        raise ValueError("메시지를 입력해 주세요.")
    guided_chat = data.get("guided_chat") is True
    state = dict(data.get("state") or {})
    previous_state = state.copy()
    selected_need = " ".join(str(state.get(key) or "")[:500] for key in ("medicine", "symptoms"))
    if emergency(message) or emergency(selected_need):
        return {"state": {**state, "urgent": True, "safety_status": "urgent"}, "urgent": True, "ai_source": "safety_rules",
                "message": "응급상황이 의심되면 즉시 119에 연락하세요."}
    if state.get("urgent"):
        return {"state": state, "urgent": True, "ai_source": "safety_rules", "message": "응급상황이 의심되면 119에 연락하세요."}
    pending = state.get("safety_status") == "pending"
    if pending and re.fullmatch(r"(?:네|예|응|있어요|해당(?:돼요|돼|됩니다))[.! ]*", message):
        return {"state": {**state, "urgent": True, "safety_status": "urgent"}, "urgent": True, "ai_source": "safety_rules",
                "message": "응급상황이 의심되면 즉시 119에 연락하세요."}
    if pending and re.fullmatch(r"(?:아니(?:요|에요)?|없어요|해당\s*없(?:어요|습니다))[.! ]*", message):
        state["safety_status"] = "answered"
    elif SAFETY_CHECK.search(message):
        state["safety_status"] = "pending"
    else:
        state.setdefault("safety_status", "not_flagged")
    previous_purpose = state.get("purpose")
    if not state.get("intent_id") and selected_need.strip():
        selected_intent = classify(selected_need)
        if selected_intent:
            state["intent_id"] = selected_intent["intent_id"]
    previous_intent = state.get("intent_id")
    medicine_followup = bool(MEDICINE_FOLLOWUP.search(message))
    ai_notice = None
    ai_source = "rules"
    ai = None
    try:
        if extract and state.get("safety_status") != "pending":
            ai = extract(message)
            ai_source = "ai"
    except AIUnavailable as error:
        ai_source = "fallback"
        ai_notice = f"{error} 기본 검색으로 조건을 정리했어요."
    ai = ai or {}
    tool_fields = {key: ai[key] for key in ("purpose", "mode", "route_profile", "facility_preference") if key in ai}
    if ai.pop("urgent", False):
        return {"state": {**state, "urgent": True, "safety_status": "urgent"}, "urgent": True, "ai_source": "ai",
                "message": "응급상황이 의심되면 즉시 119에 연락하세요."}
    ai_intent = ai.pop("intent_id", None)
    ai_purpose = ai.pop("purpose", None)
    ai_medicine = ai.pop("medicine", None)
    ai_symptoms = ai.pop("symptoms", None)
    ai_patient = ai.pop("patient", None)
    # The model can fill an unknown condition. Existing explicit choices are
    # changed only by the corresponding wording handled below.
    for key, value in ai.items():
        if not state.get(key):
            state[key] = value
            if key == "walk" and "speed" not in state:
                state["speed"] = 0.7 if value == "slow" else 1.2
    exact = EXACT_MEDICINE.search(message)
    drug_word = MEDICINE_WORDS.search(message)
    intent = classify(message, ai_intent)
    if UNKNOWN_PRODUCT.search(message):
        state.pop("medicine", None)
    elif exact or drug_word:
        state["medicine"] = (exact or drug_word)[0]
    elif ai_medicine and not intent and not medicine_followup:
        state["medicine"] = ai_medicine
    elif intent and intent["intent_id"] not in (state.get("intent_id"), "unknown"):
        state.pop("medicine", None)
    if intent and (intent["intent_id"] != "unknown" or not state.get("intent_id")):
        state["intent_id"] = intent["intent_id"]
        term = re.search(medicine_pattern(intent["keywords"] + intent["aliases"]), message, re.IGNORECASE)
        state["symptoms"] = ai_symptoms or (term[0] if term else intent["category"])
    elif exact and not intent:
        state.pop("intent_id", None)
        state.pop("symptoms", None)
    current_intent = INTENTS.get(state.get("intent_id"), {})
    state["medicine_category"] = product_category(state.get("medicine")) or current_intent.get("related_medicine_category")
    state["product_exact"] = product_category(state.get("medicine")) is not None
    if COUNSEL.search(message) and not BUYER_GRADE.search(message):
        state["consultation_required"] = True
    mentions_store = bool(STORE_MENTION.search(message))
    mentions_pharmacy = "약국" in message
    store_only = re.search(r"편의점\s*만|약국\s*(?:은|는)?\s*(?:말고|제외)", message)
    additional_store = re.search(r"(?:편의점|판매점)\s*(?:에서도|도|까지)", message)
    if (intent and intent["intent_id"] == "prescription") or (not intent and previous_purpose == "prescription"):
        state["purpose"] = "prescription"
        state.pop("store_intent", None)
    elif re.search(r"약국\s*만|일반\s*약국|편의점\s*(?:은|는)?\s*(?:말고|제외)", message) and not (mentions_store and mentions_pharmacy and not store_only and not re.search(r"약국\s*만|말고|제외", message)):
        state["purpose"] = "pharmacy"
        state["pharmacy_only"] = True
        state.pop("store_intent", None)
    elif mentions_store and (store_only or not (mentions_pharmacy or additional_store)):
        state["purpose"] = "store"
        state.pop("store_intent", None)
        state.pop("pharmacy_only", None)
    elif mentions_store or (previous_purpose == "store" and re.search(r"약국\s*도", message)):
        state.update(purpose="medicine", store_intent=True)
        state.pop("pharmacy_only", None)
    elif state.get("pharmacy_only"):
        state["purpose"] = "pharmacy"
    elif state.get("store_intent"):
        state["purpose"] = "medicine"
    elif previous_purpose == "store":
        state["purpose"] = "store"
    elif exact or drug_word:
        state["purpose"] = "medicine"
    elif intent and intent["intent_id"] == "unknown" and previous_purpose:
        state["purpose"] = previous_purpose
    elif intent and intent["related_medicine_category"]:
        state["purpose"] = "symptoms"
    elif intent or mentions_pharmacy or re.search(r"약.{0,12}(?:드실|사러|구매|살\s*수)|약.{0,8}(?:구매처|살\s*곳)", message):
        state["purpose"] = "pharmacy"
    elif ai_purpose in ("pharmacy", "symptoms", "medicine") and not previous_purpose:
        state["purpose"] = "pharmacy"
    if medicine_followup and previous_intent and not intent and not exact and not drug_word:
        state["purpose"] = previous_purpose or "symptoms"

    previous_patient = state.get("patient")
    patient_text = re.split(r"라고\s*했는데|(?:약|거)\s*말고|(?:약|거)\s*아니고", message)[-1]
    patient = re.search(r"어머니|아버지|엄마|아빠|부모님|아기|아이|자녀|제\s*약|내\s*약|나야|제가\s*(?:먹|복용)", patient_text)
    if re.fullmatch(r"(?:저|제가|나|내가|본인)(?:요|이에요|입니다|이 먹어요|이 복용해요)?[.! ]*", patient_text):
        state["patient"] = "본인"
    elif (re.fullmatch(r"(?:가족(?: 또는 지인)?|지인|친구)(?:이요|요|이에요|입니다)?[.! ]*", patient_text)
          or re.search(r"(?:가족|지인|친구)(?:이|가).{0,6}(?:먹|복용|드실)", patient_text)):
        state["patient"] = "가족 또는 지인"
    elif re.fullmatch(r"(?:복용자(?:는|를)\s*)?(?:아직\s*)?모르겠어요[.! ]*", patient_text) and not previous_patient:
        if guided_chat and previous_purpose:
            state["patient"] = "아직 모름"
    elif patient:
        state["patient"] = ("본인" if re.match(r"제|내|나야", patient[0]) else patient[0])
    elif not guided_chat and not previous_patient and ai_patient in ("본인", "어머니", "아버지", "부모님", "가족 또는 지인"):
        state["patient"] = ai_patient
    elif not guided_chat and intent and re.match(r"(?:나|저)(?:는|도)?\s+", message):
        state["patient"] = "본인"
    if state.get("patient") != previous_patient:
        for key in ("age", "age_group", "temperature_c", "symptom_duration", "consultation_required"):
            state.pop(key, None)
        if COUNSEL.search(message) or state.get("patient") in ("아기", "아이"):
            state["consultation_required"] = True
    age = re.search(r"(\d{1,3})\s*(?:세|살)", message)
    purchaser = re.search(BUYER + r"(?:만\s*)?(\d{1,3})\s*(?:세|살)", message)
    about_store = state.get("purpose") in ("medicine", "store", "symptoms")
    asking_patient_age = (guided_chat and about_store and state.get("patient")
                          and state.get("age") is None and not state.get("age_group"))
    if re.search(r"(?:제가|내가|본인이).{0,5}(?:사러|구매하|사\s*갈)", message):
        state.update(purchaser="본인", visitor="본인")
        purchaser = purchaser or re.search(r"(?:저는|나는|전)\s*(?:만\s*)?(\d{1,3})\s*(?:세|살)", message)
    if re.search(r"(?:제가|내가|저는|나는|본인이).{0,8}(?:걸어|걷|갈게|이동|직접\s*가)|직접\s*갈게", message):
        state["traveler"] = "본인"
        state.pop("traveler_age_group", None)
        if state.pop("speed_from_other_traveler", False):
            state.pop("walk", None)
            state.pop("speed", None)
            if not data.get("profile"):
                state.update(speed=1.2, walk="adult")
    elif patient and age and int(age[1]) >= 65 and re.search(r"(?:어머니|아버지|엄마|아빠|부모님).{0,6}직접\s*(?:걸어|이동|갈)", message):
        state.update(traveler=patient[0], traveler_age_group="65세 이상 고령자", speed=0.7, walk="slow", speed_from_other_traveler=True)
    if about_store and not purchaser and not asking_patient_age:
        purchaser = re.fullmatch(r"(\d{1,3})\s*(?:세|살)(?:예요|이에요|입니다)?[.!]?", message)
    adult_buyer = re.search(BUYER + r"성인(?!\s*(?:이|은|는)?\s*아니)|성인(?:이|인 제가)\s*(?:살|사|구매)", message)
    older_buyer = re.search(BUYER + r"(?:만\s*)?12\s*(?:세|살)?\s*이상|12\s*(?:세|살)?\s*이상.{0,5}(?:구매|살)", message)
    age_answer = re.fullmatch(r"(?:네[,.]?\s*)?(?:만\s*)?12\s*(?:세|살)?\s*(이상|미만)(?:이에요|입니다)?[.!]?", message) if about_store else None
    if re.search(BUYER + r"(?:만\s*)?12\s*(?:세|살)?\s*미만", message) or (age_answer and age_answer[1] == "미만"):
        state["purchaser_age"] = 11
        state.pop("purchaser_12_plus", None)
    elif adult_buyer or older_buyer or age_answer:
        state["purchaser_12_plus"] = True
        state.pop("purchaser_age", None)
    elif purchaser:
        state["purchaser_age"] = int(purchaser[1])
        state.pop("purchaser_12_plus", None)
    if adult_buyer or (purchaser and int(purchaser[1]) >= 18) or re.search(ELEMENTARY + r"(?:은|이)?\s*아니", message):
        state["purchaser_elementary"] = False
    elif BUYER_GRADE.search(message) or re.search(ELEMENTARY + r"(?:이|인 제가)\s*(?:살|사|구매)", message):
        state["purchaser_elementary"] = True
    if packages := re.search(r"(한|두|\d{1,3})\s*(?:포장|상자|박스)", message):
        state["packages"] = int({"한": 1, "두": 2}.get(packages[1], packages[1]))
    if (re.fullmatch(r"복용자\s*연령대?(?:는|를)?\s*(?:잘\s*)?모르겠어요[.! ]*", message)
            or asking_patient_age and re.fullmatch(r"(?:(?:잘|아직)\s*)?모르겠어요[.! ]*", message)):
        state["age_group"] = "잘 모르겠어요"
        state.pop("age", None)
    elif age and not age_answer and (not purchaser or not purchaser.start(1) <= age.start(1) < purchaser.end()):
        state["age"] = int(age[1])
        state.pop("age_group", None)
    elif not adult_buyer and (group := re.search(r"영유아|어린이|청소년|성인|고령자", message)):
        if not re.search(r"(?:성인|제가)이?\s*대신|고령자\s*보행", message):
            state["age_group"] = "65세 이상 고령자" if group[0] == "고령자" else group[0]
            state.pop("age", None)
    if hint := LOCATION_HINT.search(message):
        state["location_hint"] = hint[0]
    if "자동차" in message or re.fullmatch(r"(?:차|자차|차량)(?:요|로)?[.! ]*", message) or re.search(r"(?:자차|차로)\s*(?:갈|이동|바꿔)", message):
        state["mode"] = "drive"
    elif re.search(r"도보|걸어|걷", message):
        state["mode"] = "walk"
    if re.search(r"편한\s*길|편안한\s*길|덜\s*힘든|경사.{0,5}(?:적|피)", message):
        state["route_profile"] = "comfortable"
    elif re.search(r"계단.{0,8}(?:피|없|회피)", message):
        state["route_profile"] = "no_stairs"
    elif re.search(r"(?:가장\s*)?빠른\s*(?:길|경로)|최단\s*(?:길|경로|거리)", message):
        state["route_profile"] = "fastest"
    if re.search(r"일반\s*보행", message):
        state.update(speed=1.2, walk="adult")
        state.pop("speed_from_other_traveler", None)
    elif re.search(r"느린\s*보행|고령자\s*보행|천천히\s*걷", message):
        state.update(speed=0.7, walk="slow")
        state.pop("speed_from_other_traveler", None)
    facility_type = next((kind for kind, pattern in FACILITY_TYPES.items() if re.search(pattern, message)), None)
    if facility_type:
        state["facility_preference"] = facility_type
        if not re.search(r"우선|먼저|도\s*(?:찾|검색)", message):
            state["facility_type"] = facility_type
    elif mentions_store or re.search(r"모든\s*약국|약국\s*전체|시설\s*상관없|약국\s*만", message):
        state.pop("facility_type", None)
        state.pop("facility_preference", None)
    if departure := departure_in_message(message):
        state["departure"] = departure
    if re.search(r"지금 바로|지금 출발|지금은?\s*밤", message):
        state.pop("departure", None)
    if "origin" in data:
        state["origin"] = data["origin"]
    if data.get("auto_search") is True:
        if REFER_PHARMACY.search(message):
            target = data.get("previous_pharmacy_id")
            if isinstance(target, str) and target in search.by_id and search.by_id[target]["type"] != "store":
                state["target_pharmacy_id"] = target
                state["purpose"] = "prescription" if previous_purpose == "prescription" else "pharmacy"
                for key in ("facility_type", "facility_preference", "store_intent"):
                    state.pop(key, None)
        elif mentions_store or mentions_pharmacy or intent or exact:
            state.pop("target_pharmacy_id", None)
    if state.get("safety_status") == "pending":
        question = ("약 이름은 몰라도 괜찮아요. 앞서 물어본 위험 징후가 있는지 먼저 알려주세요."
                    if pending and UNKNOWN_PRODUCT.search(message) else RULES["safety_followup"])
        return {"state": state, "ai_source": "safety_rules", "safety_question": question, "message": question}
    response = {"state": state, "ai_source": ai_source, "ai_notice": ai_notice,
                "ai_applied_fields": [key for key, value in tool_fields.items() if state.get(key) == value]}
    temperature = None
    if state.get("intent_id") == "fever":
        temperature = re.search(r"(?:체온(?:은|이|을)?\s*)?(\d{2}(?:[.,]\d)?)\s*(?:°\s*C|℃|도)", message, re.IGNORECASE)
        if temperature and 30 <= (reading := float(temperature[1].replace(",", "."))) <= 45:
            state["temperature_c"] = reading
        if duration := re.search(r"(?:오늘|어제|그제|아침|저녁|방금|\d{1,2}\s*(?:시간|일)\s*전)\s*부터", message):
            state["symptom_duration"] = duration[0]
    if not state.get("purpose") and medicine_followup:
        return {**response, "message": "어떤 증상이 있나요? 증상을 알려주시면 관련 약의 종류나 약사에게 상담할 곳을 안내할게요."}
    if not state.get("purpose"):
        return {**response, "message": "필요한 도움을 알려주세요. 증상부터 이야기해도 되고, 가까운 약국만 찾을 수도 있어요."}
    info_requested = re.search(r"효능|주의사항|제품\s*예시|제품\s*정보|어떤\s*종류", message)
    new_symptom = bool(intent and intent["intent_id"] != "unknown" and state.get("intent_id") != previous_intent)
    effective, roles = apply_profile({**state, "profile": data.get("profile")})
    consult = needs_counsel(effective)
    if (new_symptom or info_requested or exact) and state.get("purpose") != "prescription" and not state.get("pharmacy_only"):
        use = current_intent.get("general_use") or current_intent.get("guidance")
        if use:
            response["medicine_info"] = {"intent_id": state.get("intent_id"), "label": current_intent.get("subject", current_intent["category"]),
                                         "text": use, "source": (current_intent.get("source") or [None])[-1]}
        product = current_intent.get("product_info")
        if exact:
            product = next((row["product_info"] for row in INTENTS.values() if row.get("product_info")
                            and normalize(row["product_info"]["name"]) == normalize(exact[0])), None)
        if product and not consult:
            response["medicine_product"] = product
        if consult:
            if roles["patientAgeGroup"] in ("영유아", "어린이") or type(state.get("age")) is int and state["age"] < 13:
                response["consultation_note"] = "어린이는 제품에 따라 연령과 체중 기준이 달라요. 보호자와 함께 약사나 의료진에게 확인해 주세요."
            else:
                response["consultation_note"] = "복용하실 분의 연령, 건강 상태와 현재 복용 중인 약을 약사나 의료진에게 먼저 알려주세요."
    if state.get("temperature_c") and temperature and state["safety_status"] == "not_flagged" and data.get("prepare_only") is True:
        state["safety_status"] = "pending"
        return {**response, "safety_question": RULES["safety_followup"], "message": RULES["safety_followup"]}
    explicit_search = mentions_pharmacy or mentions_store or re.search(r"찾아|찾고|살\s*곳|어디서|구매처|출발", message)
    if info_requested and not explicit_search and (response.get("medicine_info") or response.get("medicine_product")):
        return {**response, "information_only": True, "message": "확인한 일반의약품 정보를 정리했어요."}
    if guided_chat and not state.get("patient"):
        return {**response, "next_field": "patient"}
    if guided_chat and state.get("purpose") in ("symptoms", "medicine", "store") and not (
        roles["patientAgeGroup"] or roles["patientAgeYears"] is not None
    ):
        return {**response, "next_field": "age"}
    question = current_intent.get("followup_question")
    if state.get("intent_id") == "fever" and previous_patient != state.get("patient") and state.get("patient") not in (None, "본인") and not (roles["patientAgeGroup"] or state.get("age")):
        question = "복용하실 분의 연령대와 열이 언제부터 났는지 알려주실 수 있을까요?"
    elif state.get("intent_id") == "fever" and new_symptom and not state.get("temperature_c"):
        question = "열이 나시는군요. 체온을 재셨다면 몇 도였는지, 열은 언제부터 났는지 알려주세요."
    if not previous_purpose and not explicit_search and state.get("patient") and not intent and not state.get("medicine") and data.get("prepare_only") is True:
        question = "복용하실 분은 어떤 증상이 있나요? 약 이름은 몰라도 괜찮아요."
        return {**response, "conversation_question": question, "message": question}
    if (question and new_symptom and not explicit_search and not medicine_followup and not state.get("temperature_c")
            and data.get("prepare_only") is True):
        return {**response, "conversation_question": question, "message": question}
    if medicine_followup and previous_intent and not new_symptom:
        label = current_intent.get("subject") or current_intent.get("category")
        if label:
            response["conversation_note"] = f"앞서 말씀하신 {label}을 기준으로 이어갈게요. 복용 여부는 약사와 확인해 주세요."
    guidance = "어떤 증상 때문에 약을 찾으세요? 약 이름은 몰라도 돼요." if (
        state.get("purpose") in ("store", "medicine") and not state.get("medicine_category")
        and not state.get("product_exact") and state.get("intent_id") in (None, "unknown")
        and not state.get("consultation_required")
    ) else None
    if UNKNOWN_PRODUCT.search(message) and not guidance:
        guidance = "약 이름을 몰라도 괜찮아요. 지금 알려주신 조건으로 찾을게요."
    if not state.get("origin"):
        return {**response, "need_location": True, "store_question": guidance,
                "message": (guidance + " " if guidance else "") + "정확한 출발 위치도 선택해 주세요."}
    if guided_chat and state.get("mode") not in ("walk", "drive"):
        return {**response, "next_field": "mode", "store_question": guidance}
    auto_search = data.get("auto_search") is True
    if auto_search and state.get("target_pharmacy_id") and state.get("mode") == "drive" and re.search(r"길|경로", message):
        return {**response, "conversation_question": "편한 길은 도보 기준이에요. 이 약국까지 걸어서 가는 길을 볼까요? ‘걸어서 갈게’라고 알려주세요."}
    explicit_refresh = re.search(r"찾아|검색|출발|경로|보여|더\s*가까운", message)
    changed = any(value != previous_state.get(key) for key, value in state.items() if key != "origin") or any(
        key not in state for key in previous_state if key != "origin")
    if data.get("prepare_only") is True and not (auto_search and (changed or explicit_refresh or not data.get("has_result"))):
        return {**response, "store_question": guidance,
                "message": guidance or "검색 조건을 정리했어요. 출발 위치와 이동 조건을 확인하고 시설 찾기를 눌러 주세요."}

    conditions = {**state, "profile": data.get("profile"), "departure": state.get("departure") or data.get("demo_departure")}
    if auto_search:
        conditions.update(available_only=True, facility_id=state.get("target_pharmacy_id"))
    result = search.recommendations(conditions)
    count = sum(r["status"] in ("scheduled", "near", "open_now") for r in result["items"])
    has_stores = any(r["facility"]["type"] == "store" for r in result["items"])
    if result.get("store_only"):
        message = "등록 편의점 목록을 확인해 주세요. 실제 영업 여부와 재고는 확인되지 않았어요."
    elif count and conditions.get("mode") == "drive":
        message = f"자료상 지금 운영시간에 해당하는 약국 {count}곳이에요. 자동차 도착 시간은 외부 지도에서 확인해 주세요."
    elif count:
        message = f"예상 도착시각이 지정 자료의 운영시간에 해당하는 시설 {count}곳을 찾았어요. 방문 전에 전화로 확인해 주세요."
    else:
        message = "도착시각에 운영시간이 확인되는 시설을 찾지 못했어요. 아래 시설의 경로와 확인이 필요한 정보를 살펴보세요."
    if has_stores and not result.get("store_only"):
        message += " 등록 편의점도 함께 찾았어요. 실제 영업과 재고는 방문 전 확인해 주세요."
    return {**response, "message": " ".join(filter(None, (guidance, message))), "result": result,
            "recommendation_executed": True,
            "conditions": conditions, "store_question": guidance}
