"""Unified room-role vocabulary (docs/DATA.md §9.6). role = Korean-level grain; family = cross-country grain.
Rule: a coarser source is never split into finer roles (record availability=absent instead); the source label is
always kept as role_native."""

FAMILY = {
    "living": "LIVING", "dining": "LIVING", "kitchen": "KITCHEN",
    "bedroom_master": "BEDROOM", "bedroom": "BEDROOM", "study": "BEDROOM", "flex": "BEDROOM",
    "bathroom": "BATH", "powder_room": "BATH", "laundry": "BATH",
    "dressroom": "STORAGE", "pantry": "STORAGE", "storage": "STORAGE",
    "entrance": "CIRCULATION", "corridor": "CIRCULATION", "vestibule": "CIRCULATION",
    "balcony": "OUTDOOR",
    "ac_room": "SERVICE", "refuge": "SERVICE", "shaft": "SERVICE",
    "stair": "COMMON", "elevator": "COMMON", "elevator_hall": "COMMON",
    "room_unspecified": "HABITABLE",   # habitable room, use not given (Swiss ROOM in flats with no living label)
    "other": "OTHER",
}
ROLES = tuple(FAMILY)

NATIVE = {
    "resplan": {
        "living": "living", "bedroom": "bedroom", "bathroom": "bathroom", "kitchen": "kitchen",
        "balcony": "balcony", "veranda": "balcony", "storage": "storage", "stair": "stair",
        "garden": "other", "parking": "other", "pool": "other",
    },
    # Swiss Dwellings v3 area subtypes (residential use). ROOM = use not given → bedroom, marked inferred.
    "swiss": {
        "LIVING_ROOM": "living", "LIVING_DINING": "living", "DINING": "dining",
        "KITCHEN": "kitchen", "KITCHEN_DINING": "kitchen",
        "BEDROOM": "bedroom", "ROOM": "bedroom", "OFFICE": "study", "STUDIO": "study",
        "BATHROOM": "bathroom", "SANITARY_ROOMS": "bathroom", "WASH_AND_DRY_ROOM": "laundry",
        "CLOAKROOM": "dressroom", "STOREROOM": "storage", "BASEMENT_COMPARTMENT": "storage",
        "FOYER": "entrance", "CORRIDOR": "corridor", "CORRIDORS_AND_HALLS": "corridor",
        "BALCONY": "balcony", "LOGGIA": "balcony", "TERRACE": "balcony", "WINTERGARTEN": "balcony",
        "SHAFT": "shaft", "TECHNICAL_AREA": "shaft", "LIGHTWELL": "shaft",
        "STAIRCASE": "stair", "ELEVATOR": "elevator", "LOBBY": "elevator_hall",
    },
    # RPLAN category index (Graph2Plan data.mat rType) → role
    "rplan": {
        "0": "living", "1": "bedroom_master", "2": "kitchen", "3": "bathroom", "4": "dining",
        "5": "bedroom", "6": "study", "7": "bedroom", "8": "bedroom", "9": "balcony",
        "10": "entrance", "11": "storage", "12": "dressroom",
    },
    # Korean corrected plans (g-0.4 role strings; includes codec/editor spellings)
    "korea": {
        "거실": "living", "주방": "kitchen", "안방": "bedroom_master", "침실": "bedroom",
        "알파룸": "flex", "다목적공간": "flex",
        "욕실": "bathroom", "화장실": "bathroom", "전용욕실": "bathroom", "전용화장실": "bathroom",
        "파우더룸": "powder_room", "세탁실": "laundry",
        "드레스룸": "dressroom", "펜트리": "pantry", "팬트리": "pantry",
        "현관": "entrance", "복도": "corridor", "전실": "vestibule",
        "발코니": "balcony", "테라스": "balcony",
        "실외기실": "ac_room", "대피공간": "refuge", "구조물": "shaft",
        "계단실": "stair", "엘리베이터": "elevator", "엘리베이터홀": "elevator_hall",
        "기타": "other", "실외": "other",
    },
}
RPLAN_NAMES = {0: "LivingRoom", 1: "MasterRoom", 2: "Kitchen", 3: "Bathroom", 4: "DiningRoom", 5: "ChildRoom",
               6: "StudyRoom", 7: "SecondRoom", 8: "GuestRoom", 9: "Balcony", 10: "Entrance", 11: "Storage",
               12: "Wall-in"}
INFERRED = {("swiss", "ROOM")}


def unify(dataset, native):
    """(role, family, confidence) for a source label. Unknown labels → other, flagged."""
    role = NATIVE[dataset].get(native)
    if role is None:
        return "other", FAMILY["other"], "unmapped"
    return role, FAMILY[role], ("inferred" if (dataset, native) in INFERRED else "mapped")
