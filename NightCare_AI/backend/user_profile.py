"""Validate the optional user profile and resolve confirmed roles for a search."""

AGE_GROUPS = ("영유아", "어린이", "청소년", "성인", "65세 이상 고령자")
GENDERS = ("여성", "남성")
RELATIONS = ("본인", "가족 또는 지인", "기타", "다른 사람", "어머니", "아버지", "엄마", "아빠", "부모님", "아기", "아이", "자녀")


def role_context(profile, conditions):
    profile = profile if isinstance(profile, dict) else {}
    age = profile.get("userAgeGroup")
    gender = profile.get("userGender")
    age = age if age in AGE_GROUPS else None
    gender = gender if gender in GENDERS else None
    patient = conditions.get("patient") if conditions.get("patient") in RELATIONS else None
    purchaser = conditions.get("purchaser") if conditions.get("purchaser") in RELATIONS else None
    traveler = conditions.get("traveler") or (
        "본인" if conditions.get("visitor") == "본인" else None
    )
    traveler = traveler if traveler in RELATIONS else None
    patient_age = conditions.get("age_group")
    traveler_age = conditions.get("traveler_age_group")
    exact_patient_age = conditions.get("age")
    exact_purchaser_age = conditions.get("purchaser_age")
    exact_patient_age = exact_patient_age if type(exact_patient_age) is int and 0 <= exact_patient_age <= 130 else None
    exact_purchaser_age = exact_purchaser_age if type(exact_purchaser_age) is int and 0 <= exact_purchaser_age <= 130 else None
    return {
        "userAgeGroup": age,
        "userGender": gender,
        "patientRelation": patient,
        "patientAgeGroup": (patient_age if patient_age in (*AGE_GROUPS, "어린이 및 청소년", "잘 모르겠어요") else None)
        or (age if patient == "본인" and exact_patient_age is None else None),
        "patientAgeYears": exact_patient_age,
        "patientGender": gender if patient == "본인" else None,
        "purchaserRelation": purchaser,
        "purchaserAgeGroup": age if purchaser == "본인" and exact_purchaser_age is None else None,
        "purchaserAgeYears": exact_purchaser_age,
        "travelerRelation": traveler,
        "travelerAgeGroup": age if traveler == "본인" else traveler_age if traveler_age in AGE_GROUPS else None,
    }


def apply_profile(data):
    result = dict(data)
    roles = role_context(result.pop("profile", None), data)
    if roles["patientAgeGroup"]:
        result["age_group"] = roles["patientAgeGroup"]
    if (roles["purchaserAgeGroup"] in ("성인", "65세 이상 고령자")
            and result.get("purchaser_elementary") is not True and result.get("purchaser_12_plus") is not False):
        result["purchaser_12_plus"] = True
        result["purchaser_elementary"] = False
    if not result.get("walk") and "speed" not in result:
        if roles["travelerAgeGroup"] == "65세 이상 고령자":
            result["walk"] = "slow"
    return result, roles
