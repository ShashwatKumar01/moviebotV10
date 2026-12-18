"""MongoDB access layer using Motor (asyncio) with connection pooling and caching."""

from __future__ import annotations

import logging
import os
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
    # Ambiguous short common words that cause unrelated matches in 1-word fallbacks
    "love", "dark", "black", "white", "red", "blue", "gold", "dead", "lost",
    "king", "queen", "hero", "girl", "boy", "life", "time", "home", "city",
    "fire", "wild", "cold", "last", "good", "bad", "real", "true", "star",
})
_MONGO_TEXT_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
    "if", "in", "into", "is", "it", "no", "not", "of", "on", "or",
    "such", "that", "the", "their", "then", "there", "these", "they",
    "this", "to", "was", "will", "with",
})
_SUBTITLE_SPLIT_RE = re.compile(r"\s*(?::|\s+[\-\–\—]\s+)\s*")
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|an?)\s+", re.IGNORECASE)
_SEQUEL_TOKEN_RE = re.compile(r"^(?:\d{1,3}|ii|iii|iv|vi|vii|viii|ix|x)$", re.IGNORECASE)
_YEAR_IN_NAME_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def _extract_season_suffix(words: list[str]) -> tuple[list[str], str | None]:
    """Separate trailing season tag (e.g. S01, Season 5) so TV searches keep precision."""
    if len(words) >= 2 and re.fullmatch(r"S\d{1,2}", words[-1], re.IGNORECASE):
        return words[:-1], words[-1].upper()
    if len(words) >= 3 and words[-2].lower() == "season" and words[-1].isdigit():
        return words[:-2], f"S{int(words[-1]):02d}"
    return list(words), None


def _contains_sequel_token(words: list[str]) -> bool:
    """Return True if title words include a sequel number or Roman numeral after word 0."""
    return any(_SEQUEL_TOKEN_RE.match(w) for w in words[1:])


def _matches_query_in_memory(doc: dict[str, Any], query_clean: str) -> bool:
    """Check whether a fetched file doc satisfies all tokens of query_clean in order."""
    words = [re.escape(w) for w in re.findall(r"[A-Za-z0-9]+", query_clean) if w]
    if not words:
        return False
    if len(words) == 1:
        pat = r"(?:\b|[\.\+\-_])" + words[0] + r"(?:\b|[\.\+\-_])"
    else:
        pat = r"(?:\b|[\.\+\-_])" + r".*".join(words)
    rx = re.compile(pat, re.IGNORECASE)
    return bool(rx.search(doc.get("file_name") or ""))


def _filter_docs_by_year(docs: list[dict[str, Any]], target_year: str | None) -> list[dict[str, Any]]:
    """Reject fallback docs whose explicit filename year differs by >1 year from target_year."""
    if not target_year or not str(target_year).strip().isdigit():
        return docs
    target_y = int(str(target_year).strip())
    kept: list[dict[str, Any]] = []
    for doc in docs:
        years = [int(y) for y in _YEAR_IN_NAME_RE.findall(doc.get("file_name") or "")]
        if not years or any(abs(y - target_y) <= 1 for y in years):
            kept.append(doc)
    return kept


def generate_fallback_queries(
    raw_query: str,
    *,
    allow_subtitle_fallback: bool = False,
) -> list[str]:
    """Generate safe fallback queries without dropping sequel numbers or causing garbage hits.

    - Normal queries (allow_subtitle_fallback=False): only colon/dash splits explicitly present
      in user text and CamelCase space collapses (e.g. "Maatru Bhumi" -> "MaatruBhumi").
    - Deep-links (allow_subtitle_fallback=True): also trims TMDB subtitles back to core title
      prefixes when no sequel number (2, 3, II, etc.) would be dropped.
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

    words = re.findall(r"[A-Za-z0-9]+", clean)
    title_words, season_suffix = _extract_season_suffix(words)

    # 1. Explicit subtitle punctuation split (':' or spaced '-' / '–')
    if ":" in clean or re.search(r"\s[\-\–\—]\s", clean):
        head = _SUBTITLE_SPLIT_RE.split(clean, maxsplit=1)[0].strip()
        head_clean = re.sub(r"[^\w\s\-]", " ", head).strip()
        if head_clean:
            head_words = re.findall(r"[A-Za-z0-9]+", head_clean)
            if season_suffix and season_suffix.lower() not in head_clean.lower():
                _add(f"{head_clean} {season_suffix}")
            elif len(head_words) >= 2 or len(head_clean) >= 4:
                _add(head_clean)
            if _LEADING_ARTICLE_RE.match(head_clean):
                stripped_head = _LEADING_ARTICLE_RE.sub("", head_clean).strip()
                if len(stripped_head) >= 5:
                    _add(f"{stripped_head} {season_suffix}" if season_suffix else stripped_head)

    # 2. Space-collapsed form for CamelCase/compound filenames ("Maatru Bhumi" -> "MaatruBhumi")
    if 2 <= len(title_words) <= 3 and not any(w.isdigit() for w in title_words):
        joined = "".join(title_words)
        if len(joined) >= 6:
            _add(f"{joined} {season_suffix}" if season_suffix else joined)

    if not allow_subtitle_fallback or len(title_words) < 2:
        return candidates

    # Sequel protection: never drop digits/Roman sequel tokens (e.g. "Drishyam 3" -> "Drishyam")
    if _contains_sequel_token(title_words):
        # Preserve up through the last sequel token if subtitle followed it (e.g. "Pushpa 2 The Rule" -> "Pushpa 2")
        last_seq_idx = max(i for i, w in enumerate(title_words) if i > 0 and _SEQUEL_TOKEN_RE.match(w))
        if last_seq_idx < len(title_words) - 1:
            for count in range(min(len(title_words) - 1, last_seq_idx + 2), last_seq_idx, -1):
                prefix = " ".join(title_words[:count])
                _add(f"{prefix} {season_suffix}" if season_suffix else prefix)
        return candidates

    def _is_usable_single_word(word: str) -> bool:
        if word.isdigit() or word.lower() in _FALLBACK_STOPWORDS:
            return False
        if season_suffix:
            return len(word) >= 3
        return len(word) >= 5

    # 3. Progressive prefixes for deep-link subtitle fallback (longest to shortest, guarded head length)
    max_prefix = min(len(title_words) - 1, 5)
    for count in range(max_prefix, 1, -1):
        prefix = " ".join(title_words[:count])
        _add(f"{prefix} {season_suffix}" if season_suffix else prefix)

    if _is_usable_single_word(title_words[0]):
        _add(f"{title_words[0]} {season_suffix}" if season_suffix else title_words[0])

    if title_words[0].lower() in ("the", "a", "an") and len(title_words) >= 3:
        tail = title_words[1:]
        for count in range(min(len(tail), 4), 1, -1):
            prefix = " ".join(tail[:count])
            _add(f"{prefix} {season_suffix}" if season_suffix else prefix)
        if _is_usable_single_word(tail[0]):
            _add(f"{tail[0]} {season_suffix}" if season_suffix else tail[0])

    return candidates


class Database:
    def __init__(self, uri: str, database_name: str, collection_name: str = "Telegram_files"):
        self.uri = uri
        self.database_name = database_name
        self.collection_name = collection_name
        self._client: AsyncIOMotorClient | None = None
        self._db: AsyncIOMotorDatabase | None = None
        self._text_index_available: bool = True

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
        """Create helpful background indexes without invalid _id options."""
        for col, spec in (
            (self.files, [("file_name", 1)]),
            (self.files, [("file_name", "text")]),
            (self.join_reqs, [("user_id", 1), ("chat_id", 1)]),
        ):
            try:
                await col.create_index(spec, background=True)
            except Exception as exc:
                # Ignore pre-existing text index with different options/name (code 85 / IndexOptionsConflict)
                if getattr(exc, "code", None) not in (85, 86):
                    logger.debug("Index note for %s: %s", spec, exc)
        logger.info("MongoDB indexes verified.")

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

    async def has_join_request(self, user_id: int, chat_id: int, max_age_seconds: int = 0) -> bool:
        """Check if user has an active/pending join request for this chat.

        When max_age_seconds <= 0 (default, matching DiskwalaDl), pending requests stay
        valid indefinitely across restarts until approved, banned, or explicitly expired.
        """
        try:
            doc = await self.join_reqs.find_one({
                "$or": [
                    {"user_id": int(user_id), "chat_id": int(chat_id)},
                    {"id": int(user_id), "chat_id": int(chat_id)},
                ]
            })
            if not doc:
                return False
            if max_age_seconds <= 0:
                return True
            req_at = doc.get("requested_at")
            if req_at and isinstance(req_at, datetime):
                if req_at.tzinfo is None:
                    req_at = req_at.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - req_at).total_seconds()
                if age > max_age_seconds:
                    await self.join_reqs.delete_one({"_id": doc["_id"]})
                    return False
                return True
            await self.join_reqs.delete_one({"_id": doc["_id"]})
            return False
        except Exception:
            return False

    async def is_known_user(self, user_id: int) -> bool:
        """Return True if user_id already exists in bot_users collection."""
        try:
            return (await self.users.find_one({"_id": int(user_id)}, {"_id": 1})) is not None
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

    @staticmethod
    def _build_search_patterns(words: list[str]) -> tuple[str, str]:
        if len(words) == 1:
            raw_pattern = r"(\b|[\.\+\-_])" + words[0] + r"(\b|[\.\+\-_])"
            return raw_pattern, raw_pattern
        # Match words in sequence with flexible separators; omit trailing boundary so "S05" matches "S05E01"
        raw_pattern = r"(\b|[\.\+\-_])" + r".*[\s\.\+\-_]".join(words)
        relaxed_pattern = r".*".join(words)
        return raw_pattern, relaxed_pattern

    @staticmethod
    def _extract_text_anchors(query_clean: str) -> list[str]:
        return [
            tok
            for tok in re.findall(r"[A-Za-z0-9]+", query_clean)
            if len(tok) >= 3
            and tok.isascii()
            and tok.lower() not in _MONGO_TEXT_STOPWORDS
            and not re.fullmatch(r"s\d{1,2}", tok, re.IGNORECASE)
        ]

    async def _query_files(
        self,
        query: str,
        max_results: int = 200,
        *,
        fast_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Execute MongoDB file search using fast $text index first, avoiding full scans when possible."""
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

        raw_pattern, relaxed_pattern = self._build_search_patterns(words)
        text_anchors = self._extract_text_anchors(query_clean)
        use_caption = os.getenv("USE_CAPTION_FILTER", "").strip().lower() in ("1", "true", "yes")

        try:
            # Fast indexed path (~10-50ms) via MongoDB $text index on file_name
            if text_anchors and self._text_index_available:
                text_search = " ".join(f'"{t}"' for t in text_anchors)
                text_fn_pattern = r"(\b|[\.\+\-_])" + r".*".join(words) if len(words) > 1 else raw_pattern
                try:
                    results = await (
                        self.files.find({"$text": {"$search": text_search}, "file_name": {"$regex": text_fn_pattern, "$options": "i"}})
                        .sort("$natural", -1)
                        .limit(max_results)
                        .to_list(length=max_results)
                    )
                    if results:
                        SEARCH_CACHE.set(cache_key, results, ttl_seconds=60)
                        return results
                    if fast_only:
                        return []
                except Exception as exc:
                    msg = str(exc).lower()
                    if getattr(exc, "code", None) == 27 or "text index" in msg:
                        self._text_index_available = False
                    else:
                        logger.debug("Fast $text lookup skipped for %r: %s", query, exc)

            if fast_only and self._text_index_available and text_anchors:
                return []

            # Single combined regex scan when $text index isn't available, skipped, or caption filtering is explicitly enabled
            fn_pattern = relaxed_pattern if len(words) > 1 else raw_pattern
            if use_caption:
                regex_filter: dict[str, Any] = {
                    "$or": [
                        {"file_name": {"$regex": fn_pattern, "$options": "i"}},
                        {"caption": {"$regex": fn_pattern, "$options": "i"}},
                    ]
                }
            else:
                regex_filter = {"file_name": {"$regex": fn_pattern, "$options": "i"}}

            results = await self.files.find(regex_filter).sort("$natural", -1).limit(max_results).to_list(length=max_results)
            if results:
                SEARCH_CACHE.set(cache_key, results, ttl_seconds=60)
            else:
                # Short negative cache avoids repeated scans when multiple users search unavailable titles
                SEARCH_CACHE.set(cache_key, [], ttl_seconds=30)
            return results
        except Exception as exc:
            logger.error("Error searching MongoDB for %r: %s", query, exc)
            return []

    async def search_files(self, query: str, max_results: int = 200) -> list[dict[str, Any]]:
        """Search files in MongoDB by movie/series keyword, sorted newest ($natural: -1)."""
        return await self._query_files(query, max_results=max_results, fast_only=False)

    async def search_files_with_fallback(
        self,
        query: str,
        raw_query: str | None = None,
        max_results: int = 200,
        allow_subtitle_fallback: bool = False,
        target_year: str | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Search exact query first, falling back only to safe variants/subtitles in 1-2 fast DB hits."""
        query_clean = (query or "").strip()
        raw_clean = (raw_query or "").strip()
        primary = query_clean or raw_clean
        if not primary:
            return [], ""

        # Respect instance-level search_files overrides (e.g. unit test mocks)
        has_custom_search = "search_files" in self.__dict__

        async def _run(q: str, *, fast_only: bool) -> list[dict[str, Any]]:
            if has_custom_search:
                return await self.search_files(q, max_results=max_results)
            return await self._query_files(q, max_results=max_results, fast_only=fast_only)

        # Build bounded candidate list upfront so we know whether to avoid slow COLLSCAN on primary miss
        fallback_pool: list[str] = []
        seen_fb: set[str] = {q.lower() for q in (query_clean, raw_clean) if q}
        for source in (raw_clean, query_clean):
            if source:
                for cand in generate_fallback_queries(source, allow_subtitle_fallback=allow_subtitle_fallback):
                    if cand.lower() not in seen_fb:
                        seen_fb.add(cand.lower())
                        fallback_pool.append(cand)

        tried: set[str] = set()
        for q in (query_clean, raw_clean):
            if not q or q.lower() in tried:
                continue
            tried.add(q.lower())
            # Use fast indexed lookup first when fallback candidates remain; run single regex fallback only if needed
            files = await _run(q, fast_only=bool(fallback_pool))
            if files:
                return files, q

        if not fallback_pool:
            return [], primary

        # Single-anchor batch check for deep-link subtitle trimming: fetch shortest safe anchor once, rank in Python
        if allow_subtitle_fallback and len(fallback_pool) >= 2 and not has_custom_search:
            anchor = min(fallback_pool, key=lambda s: (len(s.split()), len(s)))
            anchor_docs = await _run(anchor, fast_only=True)
            if not anchor_docs and ":" in (raw_clean or ""):
                anchor_docs = await _run(anchor, fast_only=False)

            if anchor_docs:
                # If anchor hit cap, refine with next-shortest multi-word prefix via $text before scanning in Python
                if len(anchor_docs) >= max_results:
                    anchor_wc = len(anchor.split())
                    narrower = min(
                        (c for c in fallback_pool if len(c.split()) > anchor_wc),
                        key=lambda s: (len(s.split()), len(s)),
                        default=None,
                    )
                    if narrower:
                        narrower_docs = await _run(narrower, fast_only=True)
                        if narrower_docs:
                            anchor_docs = narrower_docs

                ordered_cands = sorted(fallback_pool, key=lambda s: (len(s.split()), len(s)), reverse=True)
                for cand in ordered_cands:
                    matched_docs = [d for d in anchor_docs if _matches_query_in_memory(d, cand)]
                    matched_docs = _filter_docs_by_year(matched_docs, target_year)
                    if matched_docs:
                        return matched_docs, cand

            # Final exact regex attempt on primary query only in case legacy filenames used underscores without $text tokens
            files = await _run(primary, fast_only=False)
            if files:
                return files, primary
            return [], primary

        for cand in fallback_pool:
            low = cand.lower()
            if low in tried:
                continue
            tried.add(low)
            files = await _run(cand, fast_only=True)
            if files:
                filtered = _filter_docs_by_year(files, target_year)
                if filtered:
                    return filtered, cand

        # If fast_only skipped regex on primary and no fallback hit, run 1 single regex attempt on primary
        if not has_custom_search:
            files = await _run(primary, fast_only=False)
            if files:
                return files, primary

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

