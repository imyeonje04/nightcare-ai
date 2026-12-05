import re
from difflib import SequenceMatcher

from catalog import data_file


def normalize(text):
    return re.sub(r"\s+", "", str(text or "")).casefold()


RULES = data_file("28_emergency_safety_rules.json")
INTENTS = {entry["intent_id"]: entry for entry in data_file("27_symptom_intent_mapping.json")["intents"]}
DESIGNATED = {normalize(item["product_name"]): item["category"] for item in data_file("13_safety_medicines.json")["products"]
              if item["registered_store_sale_designated"]}
TERMS = sorted(((normalize(term), entry) for entry in INTENTS.values() for term in entry["keywords"] + entry["aliases"]),
               key=lambda pair: (pair[1]["intent_id"] == "unknown", bool(pair[1]["related_medicine_category"]), -len(pair[0])))
EMERGENCY = re.compile("|".join(RULES["global_red_flag_patterns"] +
                                [pattern for entry in INTENTS.values() for pattern in entry["red_flag_patterns"]]))
SAFETY_CHECK = re.compile("|".join(RULES["safety_check_patterns"]))
COUNSEL = re.compile(r"임신|수유\s*중|기저\s*질환|영유아|어린이|초등학생|아기|신생아|약물\s*알레르기|약에\s*알레르기|다른\s*약.{0,12}(?:복용|먹)|(?:어떤\s*약|무슨\s*약|뭘).{0,8}(?:먹어야|복용해야|먹으면)")


def emergency(text):
    reported = re.sub(r"(?:호흡\s*곤란|흉통|마비|언어\s*장애|출혈)(?:이|가|은|는|도)?\s*없(?:어(?:요)?|습니다|고)", "", text)
    return bool(EMERGENCY.search(reported))


def classify(text, hint=None):
    compact = normalize(text)
    for term, entry in TERMS:
        if term in compact:
            return entry
    if hint in INTENTS:
        tokens = re.findall(r"[가-힣]{3,12}", text)
        near = any(len(term) >= 3 and abs(len(token) - len(term)) <= 1 and
                   sum(block.size for block in SequenceMatcher(None, token, term, autojunk=False).get_matching_blocks()) >= max(len(token), len(term)) - 1
                   for term, entry in TERMS if entry["intent_id"] == hint for token in tokens)
        if near:
            return INTENTS[hint]
    return None


def product_category(product):
    return DESIGNATED.get(normalize(product))


def needs_counsel(data):
    age = data.get("age")
    group = data.get("age_group") or ""
    return (data.get("consultation_required") is True or type(age) is int and (0 <= age < 13 or age >= 65)
            or "고령자" in group or bool(COUNSEL.search(f"{group} {data.get('symptoms', '')}")))
