"""MongoDB access layer using Motor (asyncio) with connection pooling and caching."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorDatabase

from .cache import SEARCH_CACHE

logger = logging.getLogger(__name__)

_FALLBACK_STOPWORDS = frozenset({
    "the", "a", "an", "in", "on", "at", "of", "to", "for", "and", "or",
    "is", "it", "my", "no", "mr", "ms", "mrs", "dr", "st", "la", "le", "el",
    "part", "chapter", "season", "episode", "movie", "film", "series",
    "vol", "volume", "new", "day", "man", "one", "two", "all",
})
_SUBTITLE_SPLIT_RE = re.compile(r"\s*(?::|\s+[\-\–\—]\s+)\s*")
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|an?)\s+", re.IGNORECASE)


def generate_fallback_queries(raw_query: str) -> list[str]:
    """Generate progressively shorter fallback queries for TMDB/subtitle mismatches.

    Example: "Maatrubhumi: May War Rest in Peace" -> [..., "Maatrubhumi May", "Maatrubhumi"].
    Preserves trailing season tags (e.g. S01) and skips generic single-word stopwords.
    """
    clean = (raw_query or "").strip()
    if not clean:
        return []

    candidates: list[str] = []
    seen: set[str] = {clean.lower()}

    def _add(cand: str) -> None:
        c = re.sub(r"\s+", " ", cand).strip()
        low = c.lower()
        if len(c) >= 2 and low not in seen:
            seen.add(low)
            candidates.append(c)

    # Extract trailing season tag so TV deep-links keep their season precision
    words = re.findall(r"[A-Za-z0-9]+", clean)
    season_suffix: str | None = None
    title_words = list(words)
    if len(words) >= 2 and re.fullmatch(r"S\d{1,2}", words[-1], re.IGNORECASE):
        season_suffix = words[-1].upper()
        title_words = words[:-1]
    elif len(words) >= 3 and words[-2].lower() == "season" and words[-1].isdigit():
        season_suffix = f"S{int(words[-1]):02d}"
        title_words = words[:-2]

    # 1. Subtitle split on ':' or spaced dashes (e.g. "Title: Subtitle" -> "Title")
    if ":" in clean or re.search(r"\s[\-\–\—]\s", clean):
        head = _SUBTITLE_SPLIT_RE.split(clean, maxsplit=1)[0].strip()
        head_clean = re.sub(r"[^\w\s\-]", " ", head).strip()
        if head_clean:
            if season_suffix and season_suffix.lower() not in head_clean.lower():
                _add(f"{head_clean} {season_suffix}")
            else:
                _add(head_clean)
            if _LEADING_ARTICLE_RE.match(head_clean):
                stripped_head = _LEADING_ARTICLE_RE.sub("", head_clean).strip()
                if len(stripped_head) >= 4:
                    _add(f"{stripped_head} {season_suffix}" if season_suffix else stripped_head)

    def _is_usable_single_word(word: str) -> bool:
        if word.isdigit():
            return False
        if season_suffix:
            return len(word) >= 3 and word.lower() not in _FALLBACK_STOPWORDS
        return len(word) >= 4 and word.lower() not in _FALLBACK_STOPWORDS

    # 2. Progressive right-trimming of multi-word titles (bound upper prefix length so short core words always fit)
    if len(title_words) >= 2:
        max_prefix = min(len(title_words) - 1, 5)
        for count in range(max_prefix, 1, -1):
            prefix = " ".join(title_words[:count])
            _add(f"{prefix} {season_suffix}" if season_suffix else prefix)

        if _is_usable_single_word(title_words[0]):
            _add(f"{title_words[0]} {season_suffix}" if season_suffix else title_words[0])

        # Also try stripping leading article ("The Foo Bar" -> "Foo Bar" -> "Foo")
        if title_words[0].lower() in ("the", "a", "an") and len(title_words) >= 2:
            tail = title_words[1:]
            for count in range(min(len(tail), 4), 1, -1):
                prefix = " ".join(tail[:count])
                _add(f"{prefix} {season_suffix}" if season_suffix else prefix)
            if _is_usable_single_word(tail[0]):
                _add(f"{tail[0]} {season_suffix}" if season_suffix else tail[0])

    # 3. Space-collapsed form for CamelCase/compound filenames ("Maatru Bhumi" -> "MaatruBhumi")
    if 2 <= len(title_words) <= 3 and not any(w.isdigit() for w in title_words):
        joined = "".join(title_words)
        if len(joined) >= 6:
            _add(f"{joined} {season_suffix}" if season_suffix else joined)

    # Cap total fallback queries to keep DB load bounded
    return candidates[:8]


class Database:
    def __init__(self, uri: str, database_name: str, collection_name: str = "Telegram_files"):
        self.uri = uri
        self.database_name = database_name
        self.collection_name = collection_name
        self._client: AsyncIOMotorClient | None = None
        self._db: AsyncIOMotorDatabase | None = None

    def connect(self) -> None:
        if self._client is None:
            # Connection pooling configuration for high concurrency (50k+ daily users)
            self._client = AsyncIOMotorClient(
                self.uri,
                maxPoolSize=100,
                minPoolSize=10,
                maxIdleTimeMS=45000,
                serverSelectionTimeoutMS=5000,
            )
            self._db = self._client[self.database_name]
            logger.info("MongoDB client connected to database: %s", self.database_name)

    @property
    def db(self) -> AsyncIOMotorDatabase:
        if self._db is None:
            self.connect()
        return self._db  # type: ignore

    @property
    def files(self) -> AsyncIOMotorCollection:
        return self.db[self.collection_name]

    @property
    def channels(self) -> AsyncIOMotorCollection:
        return self.db["library_channels"]

    @property
    def users(self) -> AsyncIOMotorCollection:
        return self.db["bot_users"]

    @property
    def join_reqs(self) -> AsyncIOMotorCollection:
        return self.db["join_requests"]

    async def ensure_indexes(self) -> None:
        """Create helpful compound and background indexes on collection."""
        try:
            await self.files.create_index([("file_name", 1)], background=True)
            await self.users.create_index([("_id", 1)], background=True)
            await self.join_reqs.create_index([("user_id", 1), ("chat_id", 1)], background=True)
            logger.info("MongoDB indexes verified.")
        except Exception as exc:
            logger.warning("Could not ensure indexes: %s", exc)

    async def save_join_request(self, user_id: int, chat_id: int) -> None:
        """Persist a live chat join request so user stays authorized across restarts."""
        try:
            await self.join_reqs.update_one(
                {"user_id": int(user_id), "chat_id": int(chat_id)},
                {
                    "$set": {"requested_at": datetime.now(timezone.utc)},
                    "$setOnInsert": {"user_id": int(user_id), "chat_id": int(chat_id)},
                },
                upsert=True,
            )
        except Exception as exc:
            logger.warning("Error saving join request for user %s: %s", user_id, exc)

    async def has_join_request(self, user_id: int, chat_id: int, max_age_seconds: int = 300) -> bool:
        """Check if user has an active/pending join request for this chat (default 5 min TTL)."""
        try:
            doc = await self.join_reqs.find_one({
                "$or": [
                    {"user_id": int(user_id), "chat_id": int(chat_id)},
                    {"id": int(user_id), "chat_id": int(chat_id)},
                ]
            })
            if not doc:
                return False
            req_at = doc.get("requested_at")
            if req_at and isinstance(req_at, datetime):
                if req_at.tzinfo is None:
                    req_at = req_at.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - req_at).total_seconds()
                if age > max_age_seconds:
                    await self.join_reqs.delete_one({"_id": doc["_id"]})
                    return False
                return True
            # Legacy or un-timestamped record: purge it
            await self.join_reqs.delete_one({"_id": doc["_id"]})
            return False
        except Exception:
            return False

    async def save_user(self, user_id: int, username: str | None = None, first_name: str = "") -> None:
        """Upsert a bot user into bot_users collection for broadcasting."""
        try:
            await self.users.update_one(
                {"_id": int(user_id)},
                {
                    "$set": {
                        "username": username,
                        "first_name": first_name,
                        "last_active": datetime.now(timezone.utc),
                    },
                    "$setOnInsert": {
                        "joined_at": datetime.now(timezone.utc),
                    },
                },
                upsert=True,
            )
        except Exception as exc:
            logger.warning("Error saving user %s: %s", user_id, exc)

    async def delete_user(self, user_id: int) -> bool:
        """Remove user from bot_users (e.g. when user blocks bot or deactivates account)."""
        try:
            res = await self.users.delete_one({"_id": int(user_id)})
            return res.deleted_count > 0
        except Exception as exc:
            logger.warning("Error deleting user %s: %s", user_id, exc)
            return False

    async def get_all_user_ids(self) -> list[int]:
        """Fetch distinct user IDs who have interacted with this Primary Bot."""
        user_ids: set[int] = set()
        try:
            async for doc in self.users.find({}, {"_id": 1}):
                if doc.get("_id"):
                    user_ids.add(int(doc["_id"]))
        except Exception as exc:
            logger.warning("Error loading from bot_users: %s", exc)

        return list(user_ids)

    async def get_user_count(self) -> int:
        """Return total active Primary Bot users count."""
        try:
            return await self.users.count_documents({})
        except Exception:
            return 0

    async def search_files(self, query: str, max_results: int = 200) -> list[dict[str, Any]]:
        """Search files in MongoDB by movie/series keyword.
        Matches Secondary Bot (ia_filterdb) semantics: sorts newest ($natural: -1),
        avoids trailing word-boundary blocking S05E01, and falls back to caption.
        """
        query_clean = query.strip()
        if not query_clean:
            return []

        cache_key = f"q:{query_clean.lower()}:{max_results}"
        cached = SEARCH_CACHE.get(cache_key)
        if cached is not None:
            return cached

        words = [re.escape(w) for w in query_clean.split() if w]
        if not words:
            return []

        if len(words) == 1:
            raw_pattern = r"(\b|[\.\+\-_])" + words[0] + r"(\b|[\.\+\-_])"
        else:
            # Match words in sequence with flexible separators; omit trailing boundary so "S05" matches "S05E01"
            raw_pattern = r"(\b|[\.\+\-_])" + r".*[\s\.\+\-_]".join(words)

        filter_query = {"file_name": {"$regex": raw_pattern, "$options": "i"}}

        try:
            cursor = self.files.find(filter_query).sort("$natural", -1).limit(max_results)
            results = await cursor.to_list(length=max_results)

            # Fallback 1: relaxed sequence on file_name (e.g. "Panchayat S05" -> "Panchayat.*S05")
            if not results and len(words) > 1:
                relaxed_pattern = r".*".join(words)
                cursor = self.files.find({"file_name": {"$regex": relaxed_pattern, "$options": "i"}}).sort("$natural", -1).limit(max_results)
                results = await cursor.to_list(length=max_results)

            # Fallback 2: search caption in case file_name lacked the season/title keyword
            if not results:
                cap_pattern = r".*".join(words) if len(words) > 1 else raw_pattern
                cursor = self.files.find({"caption": {"$regex": cap_pattern, "$options": "i"}}).sort("$natural", -1).limit(max_results)
                results = await cursor.to_list(length=max_results)

            if results:
                SEARCH_CACHE.set(cache_key, results, ttl_seconds=60)
            return results
        except Exception as exc:
            logger.error("Error searching MongoDB for %r: %s", query, exc)
            return []

    async def search_files_with_fallback(
        self,
        query: str,
        raw_query: str | None = None,
        max_results: int = 200,
    ) -> tuple[list[dict[str, Any]], str]:
        """Search exact query first, falling back to core/subtitle-stripped queries when empty."""
        query_clean = (query or "").strip()
        raw_clean = (raw_query or "").strip()
        primary = query_clean or raw_clean
        if not primary:
            return [], ""

        tried: set[str] = set()
        initial_queries = [q for q in (query_clean, raw_clean) if q]
        for q in initial_queries:
            low = q.lower()
            if low in tried:
                continue
            tried.add(low)
            files = await self.search_files(q, max_results=max_results)
            if files:
                return files, q

        fallback_pool: list[str] = []
        for source in (raw_clean, query_clean):
            if source:
                fallback_pool.extend(generate_fallback_queries(source))

        for cand in fallback_pool:
            low = cand.lower()
            if low in tried:
                continue
            tried.add(low)
            files = await self.search_files(cand, max_results=max_results)
            if files:
                return files, cand

        return [], primary

    async def get_file_by_id(self, file_id: str) -> dict[str, Any] | None:
        try:
            return await self.files.find_one({"_id": file_id})
        except Exception as exc:
            logger.error("Error fetching file %s: %s", file_id, exc)
            return None

    async def get_today_files(self) -> list[dict[str, Any]]:
        """Fetch all files added during today (UTC) for the Day-End Summary."""
        now = datetime.now(timezone.utc)
        start_of_day = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=timezone.utc)
        start_ts = int(start_of_day.timestamp())

        # Check by date field if present, or fallback to latest documents
        try:
            cursor = self.files.find({
                "$or": [
                    {"date": {"$gte": start_of_day}},
                    {"created_at": {"$gte": start_of_day}},
                    {"indexed_at": {"$gte": start_of_day}},
                    {"date": {"$gte": start_ts}},
                    {"timestamp": {"$gte": start_ts}},
                ]
            }).limit(200)
            docs = await cursor.to_list(length=200)
            return docs
        except Exception as exc:
            logger.warning("Error fetching today files: %s", exc)
            return []

    async def get_all_channel_ids(self) -> set[int]:
        """Fetch all dynamic library channel IDs from MongoDB."""
        try:
            cursor = self.channels.find({}, {"_id": 1})
            docs = await cursor.to_list(length=100)
            return {int(d["_id"]) for d in docs if isinstance(d.get("_id"), (int, str)) and str(d["_id"]).lstrip("-").isdigit()}
        except Exception as exc:
            logger.warning("Error fetching library channel IDs: %s", exc)
            return set()

