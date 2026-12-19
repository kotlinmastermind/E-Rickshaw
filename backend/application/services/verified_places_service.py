"""
Verified Indian Places Database Service for RideGo (MAP-003).
Provides curated & crowd-promoted Indian place search (cities, villages, localities,
landmarks, PIN codes, shops, hospitals, transit hubs) with H3/Haversine proximity ranking,
idempotent baseline seeding, and Admin CRUD operations.
"""
import json
import logging
import math
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.h3_geospatial_service import h3_service
from backend.domain.models import AddressQualityFeedback, VerifiedPlace
from backend.infrastructure.cache.redis_client import redis_client

logger = logging.getLogger("backend.services.verified_places")

INDIAN_PINCODE_REGEX = re.compile(r"^[1-9][0-9]{5}$")
VERIFIED_PLACES_CACHE_VERSION_KEY = "places:verified:version"

VALID_PLACE_TYPES = frozenset({
    "CITY",
    "VILLAGE",
    "LOCALITY",
    "LANDMARK",
    "PINCODE",
    "SHOP",
    "HOSPITAL",
    "TRANSIT",
    "ADDRESS",
    "ROAD",
    "DISTRICT",
})

BASELINE_INDIAN_PLACES: List[Dict[str, Any]] = [
    # HOSPITALS
    {
        "name": "AIIMS Patna",
        "full_address": "All India Institute of Medical Sciences, Phulwari Sharif, Patna, Bihar 801507",
        "place_type": "HOSPITAL",
        "category": "hospital",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "801507",
        "latitude": 25.5615,
        "longitude": 85.0441,
        "aliases": ["AIIMS", "All India Institute of Medical Sciences Patna", "AIIMS Phulwari"],
        "popularity_score": 9.8,
        "verified_trip_count": 420,
    },
    {
        "name": "AIIMS New Delhi",
        "full_address": "Sri Aurobindo Marg, Ansari Nagar East, New Delhi, Delhi 110029",
        "place_type": "HOSPITAL",
        "category": "hospital",
        "city": "New Delhi",
        "district": "South Delhi",
        "state": "Delhi",
        "pincode": "110029",
        "latitude": 28.5672,
        "longitude": 77.2100,
        "aliases": ["AIIMS Delhi", "AIIMS Ansari Nagar"],
        "popularity_score": 9.9,
        "verified_trip_count": 680,
    },
    {
        "name": "PMCH Patna",
        "full_address": "Patna Medical College and Hospital, Ashok Rajpath, Patna, Bihar 800004",
        "place_type": "HOSPITAL",
        "category": "hospital",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800004",
        "latitude": 25.6207,
        "longitude": 85.1589,
        "aliases": ["Patna Medical College", "PMCH"],
        "popularity_score": 8.9,
        "verified_trip_count": 290,
    },
    # LANDMARKS
    {
        "name": "Connaught Place",
        "full_address": "Connaught Place, New Delhi, Delhi 110001",
        "place_type": "LANDMARK",
        "category": "landmark",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
        "latitude": 28.6328,
        "longitude": 77.2197,
        "aliases": ["CP", "Connaught Circus", "Rajiv Chowk CP"],
        "popularity_score": 10.0,
        "verified_trip_count": 950,
    },
    {
        "name": "India Gate",
        "full_address": "Kartavya Path, India Gate, New Delhi, Delhi 110001",
        "place_type": "LANDMARK",
        "category": "monument",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
        "latitude": 28.6129,
        "longitude": 77.2295,
        "aliases": ["Kartavya Path", "India Gate Circle"],
        "popularity_score": 9.6,
        "verified_trip_count": 510,
    },
    {
        "name": "Gandhi Maidan",
        "full_address": "Gandhi Maidan, Bakarganj, Patna, Bihar 800001",
        "place_type": "LANDMARK",
        "category": "landmark",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800001",
        "latitude": 25.6180,
        "longitude": 85.1440,
        "aliases": ["Patna Gandhi Maidan", "Golghar Maidan"],
        "popularity_score": 9.4,
        "verified_trip_count": 480,
    },
    {
        "name": "Gateway of India",
        "full_address": "Apollo Bandar, Colaba, Mumbai, Maharashtra 400001",
        "place_type": "LANDMARK",
        "category": "monument",
        "city": "Mumbai",
        "district": "Mumbai City",
        "state": "Maharashtra",
        "pincode": "400001",
        "latitude": 18.9220,
        "longitude": 72.8347,
        "aliases": ["Colaba Gateway", "Taj Mahal Palace Gateway"],
        "popularity_score": 9.5,
        "verified_trip_count": 430,
    },
    # TRANSIT
    {
        "name": "Rajiv Chowk Metro",
        "full_address": "Rajiv Chowk Metro Station, Block B, Connaught Place, New Delhi, Delhi 110001",
        "place_type": "TRANSIT",
        "category": "metro_station",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
        "latitude": 28.6328,
        "longitude": 77.2197,
        "aliases": ["Rajiv Chowk", "Rajiv Chowk Station", "CP Metro"],
        "popularity_score": 9.8,
        "verified_trip_count": 820,
    },
    {
        "name": "Patna Junction Railway Station",
        "full_address": "Station Rd, Fraser Road Area, Patna, Bihar 800001",
        "place_type": "TRANSIT",
        "category": "railway_station",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800001",
        "latitude": 25.6032,
        "longitude": 85.1376,
        "aliases": ["Patna Junction", "PNBE", "Patna Railway Station"],
        "popularity_score": 9.9,
        "verified_trip_count": 890,
    },
    {
        "name": "Jay Prakash Narayan Airport (PAT)",
        "full_address": "Shaheed Pir Ali Khan Marg, Sheikhpura, Patna, Bihar 800014",
        "place_type": "TRANSIT",
        "category": "airport",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800014",
        "latitude": 25.5913,
        "longitude": 85.0880,
        "aliases": ["Patna Airport", "PAT Airport", "JPN Airport"],
        "popularity_score": 9.6,
        "verified_trip_count": 640,
    },
    # SHOPS / MARKETS
    {
        "name": "Sarojini Nagar Market",
        "full_address": "Sarojini Nagar Market, Sarojini Nagar, New Delhi, Delhi 110023",
        "place_type": "SHOP",
        "category": "market",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110023",
        "latitude": 28.5772,
        "longitude": 77.1963,
        "aliases": ["Sarojini Market", "SN Market", "Sarojini Nagar"],
        "popularity_score": 9.4,
        "verified_trip_count": 560,
    },
    {
        "name": "Boring Road Crossing",
        "full_address": "Boring Rd, Sri Krishna Puri, Patna, Bihar 800001",
        "place_type": "SHOP",
        "category": "commercial_hub",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800001",
        "latitude": 25.6110,
        "longitude": 85.1208,
        "aliases": ["Boring Road", "Boring Road Chauraha"],
        "popularity_score": 9.1,
        "verified_trip_count": 410,
    },
    {
        "name": "P&M Mall Patna",
        "full_address": "Patliputra Kurji Rd, Patliputra Industrial Area, Patna, Bihar 800013",
        "place_type": "SHOP",
        "category": "shopping_mall",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800013",
        "latitude": 25.6272,
        "longitude": 85.1072,
        "aliases": ["P and M Mall", "PM Mall", "Patliputra Mall"],
        "popularity_score": 8.7,
        "verified_trip_count": 260,
    },
    # CITIES
    {
        "name": "Rajgir",
        "full_address": "Rajgir, Nalanda District, Bihar 803116",
        "place_type": "CITY",
        "category": "city",
        "city": "Rajgir",
        "district": "Nalanda",
        "state": "Bihar",
        "pincode": "803116",
        "latitude": 25.0285,
        "longitude": 85.4209,
        "aliases": ["Rajgir Town", "Rajgir Nalanda"],
        "popularity_score": 8.8,
        "verified_trip_count": 210,
    },
    {
        "name": "Patna",
        "full_address": "Patna, Bihar 800001",
        "place_type": "CITY",
        "category": "city",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800001",
        "latitude": 25.5941,
        "longitude": 85.1376,
        "aliases": ["Patna City", "Patliputra"],
        "popularity_score": 9.5,
        "verified_trip_count": 720,
    },
    {
        "name": "New Delhi",
        "full_address": "New Delhi, Delhi 110001",
        "place_type": "CITY",
        "category": "city",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "aliases": ["Delhi", "Dilli", "NCT Delhi"],
        "popularity_score": 9.9,
        "verified_trip_count": 1100,
    },
    # LOCALITIES
    {
        "name": "Phulwari Sharif",
        "full_address": "Phulwari Sharif, Patna, Bihar 801505",
        "place_type": "LOCALITY",
        "category": "locality",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "801505",
        "latitude": 25.5736,
        "longitude": 85.0706,
        "aliases": ["Phulwari", "Phulwarisharif"],
        "popularity_score": 8.9,
        "verified_trip_count": 320,
    },
    {
        "name": "Kankarbagh",
        "full_address": "Kankarbagh, Patna, Bihar 800020",
        "place_type": "LOCALITY",
        "category": "locality",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800020",
        "latitude": 25.5996,
        "longitude": 85.1611,
        "aliases": ["Kankarbagh Main Road", "Kankarbagh Colony"],
        "popularity_score": 9.0,
        "verified_trip_count": 390,
    },
    {
        "name": "Hauz Khas",
        "full_address": "Hauz Khas, New Delhi, Delhi 110016",
        "place_type": "LOCALITY",
        "category": "locality",
        "city": "New Delhi",
        "district": "South Delhi",
        "state": "Delhi",
        "pincode": "110016",
        "latitude": 28.5494,
        "longitude": 77.2001,
        "aliases": ["HKV", "Hauz Khas Village"],
        "popularity_score": 9.2,
        "verified_trip_count": 410,
    },
    # VILLAGES
    {
        "name": "Bihta",
        "full_address": "Bihta Village, Bihta Block, Patna, Bihar 801103",
        "place_type": "VILLAGE",
        "category": "village",
        "city": "Bihta",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "801103",
        "latitude": 25.5564,
        "longitude": 84.8685,
        "aliases": ["Bihta Village", "Bihta Chowk", "IIT Patna Bihta"],
        "popularity_score": 8.5,
        "verified_trip_count": 180,
    },
    {
        "name": "Maner Sharif",
        "full_address": "Maner Sharif Village, Maner, Patna, Bihar 801108",
        "place_type": "VILLAGE",
        "category": "village",
        "city": "Maner",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "801108",
        "latitude": 25.6473,
        "longitude": 84.8768,
        "aliases": ["Maner", "Maner Dargah"],
        "popularity_score": 8.2,
        "verified_trip_count": 120,
    },
    # PINCODES
    {
        "name": "110001 - Connaught Place / New Delhi GPO",
        "full_address": "New Delhi GPO, Connaught Place, New Delhi, Delhi 110001",
        "place_type": "PINCODE",
        "category": "postcode",
        "city": "New Delhi",
        "district": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
        "latitude": 28.6328,
        "longitude": 77.2197,
        "aliases": ["110001", "New Delhi 110001"],
        "popularity_score": 9.3,
        "verified_trip_count": 300,
    },
    {
        "name": "800001 - Patna GPO / Fraser Road",
        "full_address": "Patna GPO, Fraser Road Area, Patna, Bihar 800001",
        "place_type": "PINCODE",
        "category": "postcode",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "800001",
        "latitude": 25.6093,
        "longitude": 85.1376,
        "aliases": ["800001", "Patna 800001"],
        "popularity_score": 9.2,
        "verified_trip_count": 280,
    },
    {
        "name": "801505 - Phulwari Sharif",
        "full_address": "Phulwari Sharif Post Office, Patna, Bihar 801505",
        "place_type": "PINCODE",
        "category": "postcode",
        "city": "Patna",
        "district": "Patna",
        "state": "Bihar",
        "pincode": "801505",
        "latitude": 25.5736,
        "longitude": 85.0706,
        "aliases": ["801505", "Phulwari 801505"],
        "popularity_score": 8.4,
        "verified_trip_count": 140,
    },
]


def normalize_place_text(text: Optional[str]) -> str:
    """Normalize names without discarding Devanagari or other Indian scripts."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", str(text)).casefold()
    chars = []
    for char in normalized:
        # Keep letters and numbers from every Unicode script (including Hindi).
        # Combining marks remain attached to the preceding base character.
        category = unicodedata.category(char)
        if char.isalnum() or category.startswith("M"):
            chars.append(char)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


# Common Indian locality words typed in Hindi, Hinglish, or alternate spellings.
# Variants are deliberately small and conservative; they expand only known place
# words and do not invent or alter a destination's coordinates.
PLACE_QUERY_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "chowk": ("chauk", "chok", "चौक"),
    "chauk": ("chowk", "chok", "चौक"),
    "chok": ("chowk", "chauk", "चौक"),
    "चौक": ("chowk", "chauk", "chok"),
    "bazaar": ("bazar", "bajar", "बाजार", "बाज़ार"),
    "bazar": ("bazaar", "bajar", "बाजार", "बाज़ार"),
    "bajar": ("bazaar", "bazar", "बाजार", "बाज़ार"),
    "बाजार": ("bazaar", "bazar", "bajar", "बाज़ार"),
    "बाज़ार": ("bazaar", "bazar", "bajar", "बाजार"),
    "gali": ("gully", "lane", "गली"),
    "gully": ("gali", "lane", "गली"),
    "lane": ("gali", "gully", "लेन", "गली"),
    "गली": ("gali", "gully", "lane"),
    "mohalla": ("मोहल्ला", "मुहल्ला"),
    "मोहल्ला": ("mohalla", "मुहल्ला"),
    "मुहल्ला": ("mohalla", "मोहल्ला"),
    "mandir": ("temple", "मंदिर"),
    "temple": ("mandir", "मंदिर"),
    "मंदिर": ("mandir", "temple"),
    "masjid": ("mosque", "मस्जिद"),
    "mosque": ("masjid", "मस्जिद"),
    "मस्जिद": ("masjid", "mosque"),
    "dukan": ("shop", "दुकान"),
    "shop": ("dukan", "दुकान"),
    "दुकान": ("dukan", "shop"),
}


def expand_place_query_variants(query: Optional[str], max_variants: int = 8) -> List[str]:
    """Return normalized original + conservative local-word spelling variants."""
    normalized = normalize_place_text(query)
    if not normalized:
        return []
    variants = [normalized]
    tokens = normalized.split()
    for index, token in enumerate(tokens):
        replacements = PLACE_QUERY_SYNONYMS.get(token, ())
        for replacement in replacements:
            candidate_tokens = list(tokens)
            candidate_tokens[index] = normalize_place_text(replacement)
            candidate = " ".join(part for part in candidate_tokens if part)
            if candidate and candidate not in variants:
                variants.append(candidate)
                if len(variants) >= max(1, max_variants):
                    return variants
    return variants


def _parse_aliases(aliases_json: Optional[str]) -> List[str]:
    if not aliases_json:
        return []
    try:
        parsed = json.loads(aliases_json)
        if isinstance(parsed, list):
            return [str(a).strip() for a in parsed if str(a).strip()]
    except (TypeError, ValueError):
        pass
    return []


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r * c


async def _bump_verified_cache_version() -> None:
    try:
        await redis_client.incr(VERIFIED_PLACES_CACHE_VERSION_KEY)
    except Exception:
        pass


def serialize_verified_place(
    row: VerifiedPlace,
    proximity: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    dist_km = None
    if proximity is not None and proximity[0] is not None and proximity[1] is not None:
        dist_km = round(
            _haversine_km(float(proximity[0]), float(proximity[1]), float(row.latitude), float(row.longitude)),
            2,
        )

    return {
        "id": row.id,
        "mapbox_id": row.mapbox_id or row.id,
        "name": row.name,
        "full_address": row.full_address,
        "latitude": round(float(row.latitude), 6),
        "longitude": round(float(row.longitude), 6),
        "category": row.category or (row.place_type or "").lower(),
        "place_type": row.place_type,
        "pincode": row.pincode,
        "city": row.city,
        "district": row.district,
        "state": row.state,
        "provider": "VERIFIED_PLACES_DB",
        "is_verified": bool(row.is_verified),
        "requires_retrieve": False,
        "distance_km": dist_km,
        "verified_trip_count": int(row.verified_trip_count or 0),
        "popularity_score": float(row.popularity_score or 0.0),
        "aliases": _parse_aliases(row.aliases_json),
        "source": row.source,
    }


def _score_place_candidate(
    row: VerifiedPlace,
    q_raw: str,
    q_norm: str,
    q_tokens: List[str],
    is_pincode: bool,
    proximity: Optional[Tuple[float, float]],
    prox_h3_cell: Optional[str],
    prox_h3_disk: set[str],
    q_variants: Optional[List[str]] = None,
) -> Tuple[float, Optional[float]]:
    name_norm = row.normalized_name or normalize_place_text(row.name)
    aliases = _parse_aliases(row.aliases_json)
    alias_norms = [normalize_place_text(a) for a in aliases]
    searchable_blob = normalize_place_text(
        " ".join(
            filter(
                None,
                [
                    row.name,
                    " ".join(aliases),
                    row.full_address,
                    row.city,
                    row.district,
                    row.state,
                    row.pincode,
                    row.category,
                    row.place_type,
                ],
            )
        )
    )

    text_score = 0.0
    if is_pincode:
        if row.pincode == q_raw:
            text_score += 140.0
            if (row.place_type or "").upper() == "PINCODE":
                text_score += 30.0
        elif row.pincode and row.pincode.startswith(q_raw):
            text_score += 80.0
        elif q_raw in searchable_blob:
            text_score += 40.0
    elif q_norm:
        variants = q_variants or [q_norm]
        if any(name_norm == variant for variant in variants):
            text_score += 120.0
        elif any(variant in alias_norms for variant in variants):
            text_score += 110.0
        elif any(
            name_norm.startswith(variant) or any(alias.startswith(variant) for alias in alias_norms)
            for variant in variants
        ):
            text_score += 75.0
        elif any(
            variant in name_norm or any(variant in alias for alias in alias_norms)
            for variant in variants
        ):
            text_score += 50.0
        elif any(variant in searchable_blob for variant in variants):
            text_score += 30.0

        if q_tokens:
            matched_tokens = sum(1 for tok in q_tokens if tok in searchable_blob)
            if matched_tokens == len(q_tokens):
                text_score += 35.0
            elif matched_tokens > 0:
                text_score += 18.0 * (matched_tokens / len(q_tokens))

    if q_norm and text_score <= 0.0:
        return 0.0, None

    dist_km: Optional[float] = None
    proximity_boost = 0.0
    if proximity is not None and proximity[0] is not None and proximity[1] is not None:
        dist_km = _haversine_km(float(proximity[0]), float(proximity[1]), float(row.latitude), float(row.longitude))
        proximity_boost += max(0.0, 25.0 / (1.0 + (dist_km / 8.0)))

        row_h3 = row.h3_index or h3_service.get_h3_cell(float(row.latitude), float(row.longitude))
        if prox_h3_cell and row_h3 == prox_h3_cell:
            proximity_boost += 20.0
        elif row_h3 and row_h3 in prox_h3_disk:
            proximity_boost += 12.0

    trip_boost = min(20.0, math.log1p(max(0, int(row.verified_trip_count or 0))) * 3.0)
    pop_boost = min(15.0, float(row.popularity_score or 0.0) * 1.5)

    total_score = text_score + proximity_boost + trip_boost + pop_boost
    return total_score, dist_km


async def search_verified_places(
    db: AsyncSession,
    query: str,
    proximity: Optional[Tuple[float, float]] = None,
    place_type: Optional[str] = None,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    Searches VerifiedPlace (is_verified == True) across Indian place names, aliases,
    addresses, cities, districts, PIN codes, categories, and place types.
    Applies Indian PIN regex priority, exact/prefix boost, H3/Haversine proximity boost,
    and verified_trip_count / popularity_score ranking.
    """
    q_raw = (query or "").strip()
    q_norm = normalize_place_text(q_raw)
    query_variants = expand_place_query_variants(q_raw)
    is_pincode = bool(INDIAN_PINCODE_REGEX.match(q_raw))
    q_tokens = [tok for tok in q_norm.split() if len(tok) >= 2] if q_norm else []

    stmt = select(VerifiedPlace).where(VerifiedPlace.is_verified.is_(True))
    if place_type and place_type.strip():
        stmt = stmt.where(func.upper(VerifiedPlace.place_type) == place_type.strip().upper())

    if is_pincode:
        stmt = stmt.where(
            or_(
                VerifiedPlace.pincode == q_raw,
                VerifiedPlace.pincode.ilike(f"{q_raw}%"),
                VerifiedPlace.full_address.ilike(f"%{q_raw}%"),
                VerifiedPlace.aliases_json.ilike(f"%{q_raw}%"),
            )
        )
    elif q_norm:
        token_clauses = []
        search_terms = [q_raw, *query_variants, *q_tokens[:4]]
        for term in dict.fromkeys(t for t in search_terms if t):
            pat = f"%{term}%"
            token_clauses.extend([
                VerifiedPlace.name.ilike(pat),
                VerifiedPlace.normalized_name.ilike(pat),
                VerifiedPlace.aliases_json.ilike(pat),
                VerifiedPlace.full_address.ilike(pat),
                VerifiedPlace.city.ilike(pat),
                VerifiedPlace.district.ilike(pat),
                VerifiedPlace.pincode.ilike(pat),
                VerifiedPlace.category.ilike(pat),
                VerifiedPlace.place_type.ilike(pat),
            ])
        if token_clauses:
            stmt = stmt.where(or_(*token_clauses))

    stmt = stmt.order_by(
        VerifiedPlace.verified_trip_count.desc(),
        VerifiedPlace.popularity_score.desc(),
    ).limit(max(limit * 12, 100))

    rows = (await db.execute(stmt)).scalars().all()
    if not rows:
        return []

    has_prox = proximity is not None and proximity[0] is not None and proximity[1] is not None
    prox_h3_cell: Optional[str] = None
    prox_h3_disk: set[str] = set()
    if has_prox:
        prox_h3_cell = h3_service.get_h3_cell(float(proximity[0]), float(proximity[1]))
        if prox_h3_cell:
            prox_h3_disk = h3_service.get_h3_disk(prox_h3_cell, k=2)

    scored: List[Tuple[float, float, VerifiedPlace]] = []
    for row in rows:
        score, dist_km = _score_place_candidate(
            row=row,
            q_raw=q_raw,
            q_norm=q_norm,
            q_tokens=q_tokens,
            is_pincode=is_pincode,
            q_variants=query_variants,
            proximity=proximity if has_prox else None,
            prox_h3_cell=prox_h3_cell,
            prox_h3_disk=prox_h3_disk,
        )
        if score > 0.0:
            scored.append((score, dist_km if dist_km is not None else 1e9, row))

    scored.sort(key=lambda item: (-item[0], item[1], -int(item[2].verified_trip_count or 0)))
    return [
        serialize_verified_place(row, proximity=proximity if has_prox else None)
        for _, _, row in scored[:limit]
    ]


async def seed_baseline_places(db: AsyncSession, force: bool = False) -> Dict[str, Any]:
    """
    Idempotently seeds representative Indian places across CITY, VILLAGE, LOCALITY,
    LANDMARK, PINCODE, SHOP, HOSPITAL, and TRANSIT place types.
    """
    existing_rows = (
        await db.execute(select(VerifiedPlace.normalized_name, VerifiedPlace.place_type))
    ).all()
    existing_keys = {(r[0], (r[1] or "").upper()) for r in existing_rows}

    if existing_keys and not force:
        # Check if all baseline entries exist; still insert any missing ones idempotently
        pass

    inserted = 0
    for item in BASELINE_INDIAN_PLACES:
        norm_name = normalize_place_text(item["name"])
        ptype = item["place_type"].upper()
        if (norm_name, ptype) in existing_keys:
            continue

        h3_idx = h3_service.get_h3_cell(float(item["latitude"]), float(item["longitude"]))
        row = VerifiedPlace(
            name=item["name"],
            normalized_name=norm_name,
            aliases_json=json.dumps(item.get("aliases", [])),
            full_address=item["full_address"],
            place_type=ptype,
            category=item.get("category"),
            city=item.get("city"),
            district=item.get("district"),
            state=item.get("state"),
            pincode=item.get("pincode"),
            latitude=float(item["latitude"]),
            longitude=float(item["longitude"]),
            h3_index=h3_idx,
            popularity_score=float(item.get("popularity_score", 1.0)),
            verified_trip_count=int(item.get("verified_trip_count", 0)),
            is_verified=True,
            source="BASELINE_SEED",
        )
        db.add(row)
        existing_keys.add((norm_name, ptype))
        inserted += 1

    if inserted > 0:
        await db.commit()
        await _bump_verified_cache_version()

    total = int((await db.scalar(select(func.count(VerifiedPlace.id)))) or 0)
    return {"seeded": inserted, "total_verified_places": total}


async def upsert_verified_place(db: AsyncSession, values: Dict[str, Any]) -> Dict[str, Any]:
    """Creates or updates a VerifiedPlace entry."""
    name = str(values.get("name", "")).strip()
    full_address = str(values.get("full_address") or name).strip()
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Place name must be at least 2 characters.")

    try:
        lat = float(values["latitude"])
        lng = float(values["longitude"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Valid latitude and longitude are required.")

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise HTTPException(status_code=422, detail="Coordinates out of valid latitude/longitude bounds.")

    place_type = str(values.get("place_type") or "LANDMARK").strip().upper()
    if place_type not in VALID_PLACE_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid place_type '{place_type}'. Must be one of {sorted(VALID_PLACE_TYPES)}.",
        )

    pincode = values.get("pincode")
    if pincode is not None:
        pincode = str(pincode).strip() or None
        if pincode and not INDIAN_PINCODE_REGEX.match(pincode):
            raise HTTPException(status_code=422, detail="Indian PIN code must be 6 digits starting with 1-9.")

    norm_name = normalize_place_text(name)
    aliases_raw = values.get("aliases")
    if aliases_raw is not None:
        aliases_json = json.dumps([str(a).strip() for a in aliases_raw if str(a).strip()])
    elif values.get("aliases_json") is not None:
        aliases_json = str(values["aliases_json"])
    else:
        aliases_json = json.dumps([])

    h3_idx = h3_service.get_h3_cell(lat, lng)
    place_id = values.get("id")
    mapbox_id = values.get("mapbox_id")

    existing: Optional[VerifiedPlace] = None
    if place_id:
        existing = await db.get(VerifiedPlace, place_id)
    if not existing and mapbox_id:
        existing = (
            await db.execute(select(VerifiedPlace).where(VerifiedPlace.mapbox_id == mapbox_id))
        ).scalar_one_or_none()
    if not existing:
        existing = (
            await db.execute(
                select(VerifiedPlace).where(
                    VerifiedPlace.normalized_name == norm_name,
                    VerifiedPlace.place_type == place_type,
                )
            )
        ).scalar_one_or_none()

    if existing:
        existing.name = name[:180]
        existing.normalized_name = norm_name[:180]
        existing.full_address = full_address[:500]
        existing.place_type = place_type
        existing.category = (str(values["category"]).strip()[:64] if values.get("category") else existing.category)
        existing.city = (str(values["city"]).strip()[:100] if values.get("city") else existing.city)
        existing.district = (str(values["district"]).strip()[:100] if values.get("district") else existing.district)
        existing.state = (str(values["state"]).strip()[:100] if values.get("state") else existing.state)
        existing.pincode = pincode if pincode is not None else existing.pincode
        existing.latitude = lat
        existing.longitude = lng
        existing.h3_index = h3_idx
        if mapbox_id:
            existing.mapbox_id = mapbox_id[:128]
        if aliases_raw is not None or values.get("aliases_json") is not None:
            existing.aliases_json = aliases_json
        if "is_verified" in values and values["is_verified"] is not None:
            existing.is_verified = bool(values["is_verified"])
        if "popularity_score" in values and values["popularity_score"] is not None:
            existing.popularity_score = float(values["popularity_score"])
        if "verified_trip_count" in values and values["verified_trip_count"] is not None:
            existing.verified_trip_count = int(values["verified_trip_count"])
        if values.get("source"):
            existing.source = str(values["source"])[:40]
        row = existing
    else:
        row = VerifiedPlace(
            name=name[:180],
            normalized_name=norm_name[:180],
            aliases_json=aliases_json,
            full_address=full_address[:500],
            place_type=place_type,
            category=str(values["category"]).strip()[:64] if values.get("category") else None,
            city=str(values["city"]).strip()[:100] if values.get("city") else None,
            district=str(values["district"]).strip()[:100] if values.get("district") else None,
            state=str(values["state"]).strip()[:100] if values.get("state") else None,
            pincode=pincode,
            latitude=lat,
            longitude=lng,
            h3_index=h3_idx,
            mapbox_id=mapbox_id[:128] if mapbox_id else None,
            osm_id=str(values["osm_id"])[:64] if values.get("osm_id") else None,
            popularity_score=float(values.get("popularity_score", 1.0) or 1.0),
            verified_trip_count=int(values.get("verified_trip_count", 0) or 0),
            is_verified=bool(values.get("is_verified", True)),
            source=str(values.get("source") or "ADMIN")[:40],
        )
        db.add(row)

    await db.commit()
    await db.refresh(row)
    await _bump_verified_cache_version()
    return serialize_verified_place(row)


async def list_verified_places(
    db: AsyncSession,
    query: Optional[str] = None,
    place_type: Optional[str] = None,
    city: Optional[str] = None,
    is_verified: Optional[bool] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    stmt = select(VerifiedPlace)
    count_stmt = select(func.count(VerifiedPlace.id))

    filters = []
    if query and query.strip():
        pat = f"%{query.strip()}%"
        filters.append(
            or_(
                VerifiedPlace.name.ilike(pat),
                VerifiedPlace.full_address.ilike(pat),
                VerifiedPlace.city.ilike(pat),
                VerifiedPlace.pincode.ilike(pat),
            )
        )
    if place_type and place_type.strip():
        filters.append(func.upper(VerifiedPlace.place_type) == place_type.strip().upper())
    if city and city.strip():
        filters.append(VerifiedPlace.city.ilike(f"%{city.strip()}%"))
    if is_verified is not None:
        filters.append(VerifiedPlace.is_verified.is_(is_verified))

    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = int((await db.scalar(count_stmt)) or 0)
    rows = (
        await db.execute(
            stmt.order_by(VerifiedPlace.verified_trip_count.desc(), VerifiedPlace.name.asc())
            .offset(max(0, offset))
            .limit(max(1, min(200, limit)))
        )
    ).scalars().all()

    items = [serialize_verified_place(r) for r in rows]
    return {
        "places": items,
        "total": total,
        "count": len(items),
        "limit": limit,
        "offset": offset,
    }


async def delete_verified_place(db: AsyncSession, place_id: str) -> Dict[str, Any]:
    row = await db.get(VerifiedPlace, place_id)
    if not row:
        raise HTTPException(status_code=404, detail="Verified place not found.")
    await db.delete(row)
    await db.commit()
    await _bump_verified_cache_version()
    return {"deleted": True, "id": place_id}


async def promote_feedback_to_verified_place(
    db: AsyncSession,
    feedback_id: Optional[str] = None,
    place_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Promotes an address quality feedback report (or admin-curated correction)
    into a verified place in the `verified_places` table.
    """
    feedback_row = None
    if feedback_id:
        feedback_row = await db.get(AddressQualityFeedback, feedback_id)
        if not feedback_row:
            raise HTTPException(status_code=404, detail="Address quality feedback record not found.")

    payload = dict(place_data or {})
    if not payload.get("name") or payload.get("latitude") is None or payload.get("longitude") is None:
        raise HTTPException(
            status_code=422,
            detail="Promoted verified place requires name, latitude, and longitude.",
        )

    payload["is_verified"] = True
    payload.setdefault("source", "FEEDBACK_PROMOTED" if feedback_row else "ADMIN_PROMOTED")
    if feedback_row and feedback_row.rating and feedback_row.rating >= 4:
        payload.setdefault("popularity_score", 5.0)
    return await upsert_verified_place(db, payload)
