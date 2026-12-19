import os
import re
import sys
import unittest
from unittest.mock import MagicMock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# Mock pyrogram types to avoid sandbox network/socket hangs
mock_pyrogram = MagicMock()
mock_types = MagicMock()

class MockWebAppInfo:
    def __init__(self, url=None):
        self.url = url


class MockButton:
    def __init__(self, text, url=None, callback_data=None, web_app=None):
        self.text = text
        self.url = url
        self.callback_data = callback_data
        self.web_app = web_app


class MockMarkup:
    def __init__(self, inline_keyboard):
        self.inline_keyboard = inline_keyboard


mock_types.InlineKeyboardButton = MockButton
mock_types.InlineKeyboardMarkup = MockMarkup
mock_types.WebAppInfo = MockWebAppInfo


class MockCallbackQuery:
    pass


class MockMessage:
    pass


mock_types.CallbackQuery = MockCallbackQuery
mock_types.Message = MockMessage

class MockRPCError(Exception):
    pass

class MockUserNotParticipant(MockRPCError):
    pass

class MockChatAdminRequired(MockRPCError):
    pass

class MockFloodWait(MockRPCError):
    def __init__(self, value=1):
        self.value = value
        super().__init__(f"FLOOD_WAIT_{value}")

mock_errors = MagicMock()
mock_errors.RPCError = MockRPCError
mock_errors.UserNotParticipant = MockUserNotParticipant
mock_errors.ChatAdminRequired = MockChatAdminRequired
mock_errors.FloodWait = MockFloodWait

sys.modules["pyrogram"] = mock_pyrogram
sys.modules["pyrogram.types"] = mock_types
sys.modules["pyrogram.errors"] = mock_errors
sys.modules["pyrogram.filters"] = MagicMock()

class MockStopPropagation(Exception):
    pass


mock_pyrogram.StopPropagation = MockStopPropagation

mock_enums = MagicMock()
mock_enums.ChatMemberStatus = MagicMock()
mock_enums.ChatMemberStatus.LEFT = "left"
mock_enums.ChatMemberStatus.BANNED = "banned"
mock_enums.ChatType = MagicMock()
mock_enums.ChatType.PRIVATE = "private"
mock_enums.ChatType.GROUP = "group"
mock_enums.ChatType.SUPERGROUP = "supergroup"
mock_pyrogram.enums = mock_enums
sys.modules["pyrogram.enums"] = mock_enums

# Mock motor to prevent DNS resolution in sandbox
sys.modules["motor"] = MagicMock()
sys.modules["motor.motor_asyncio"] = MagicMock()

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from autofilter_bot.core.release_parse import parse_release
from autofilter_bot.core.tmdb import (
    MediaMeta,
    format_screenshot_1_caption,
    format_screenshot_2_caption,
    format_autofilter_caption,
    format_media_caption,
    is_released_within_days,
)
from autofilter_bot.bot.keyboards import (
    build_autofilter_keyboard,
    build_admin_alert_keyboard,
    build_screenshot_1_keyboard,
    build_screenshot_2_keyboard,
    build_title_selection_keyboard,
    release_preview_keyboard,
    extract_button_label,
)
from autofilter_bot.bot.broadcast import parse_inline_buttons, render_progress_bar
from autofilter_bot.core.cache import TTLCache


class TestAutoFilterCore(unittest.TestCase):
    def test_release_parse_movie(self):
        rel = parse_release("The.Holiday.Spark.2026.720p.WEB-DL.Hindi.English.mkv")
        self.assertEqual(rel.title, "The Holiday Spark")
        self.assertEqual(rel.year, "2026")
        self.assertFalse(rel.is_tv)
        self.assertEqual(rel.quality, "720P")

    def test_release_parse_tv_series(self):
        rel = parse_release("Chaar Yaar S01 E03 2026 1080p WEB-DL.mkv")
        self.assertEqual(rel.title, "Chaar Yaar")
        self.assertEqual(rel.year, "2026")
        self.assertTrue(rel.is_tv)
        self.assertEqual(rel.season, 1)
        self.assertEqual(rel.episode, 3)

    def test_year_sorting_flow(self):
        """Verify that when multiple matching titles exist (e.g. Love Always 2026 and 2025),
        relevance + Year descending places Love Always (2026) first, then Love Always (2025),
        then other matching titles with their actual movie titles.
        """
        raw_items = [
            {"title": "Mothevari Love Story", "year": "2025", "files": [1]},
            {"title": "Love Always", "year": "2025", "files": [2]},
            {"title": "Love Always", "year": "2026", "files": [3]},
            {"title": "Anyway Im Falling in Love", "year": "2024", "files": [4]},
        ]
        clean_q = "love always"

        def get_relevance(title: str) -> int:
            t = title.lower().strip()
            if t == clean_q:
                return 100
            if t.startswith(clean_q):
                return 80
            if clean_q in t:
                return 60
            return 40

        def sort_key(item):
            rel = get_relevance(item["title"])
            raw_y = item.get("year")
            y = int(raw_y) if raw_y and str(raw_y).isdigit() else 0
            return (rel, y)

        sorted_items = sorted(raw_items, key=sort_key, reverse=True)
        self.assertEqual(sorted_items[0]["title"], "Love Always")
        self.assertEqual(sorted_items[0]["year"], "2026")
        self.assertEqual(sorted_items[1]["title"], "Love Always")
        self.assertEqual(sorted_items[1]["year"], "2025")
        self.assertEqual(sorted_items[2]["title"], "Mothevari Love Story")
        self.assertEqual(sorted_items[3]["title"], "Anyway Im Falling in Love")

    def test_title_selection_keyboard(self):
        grouped = [
            {"title": "Love Always", "year": "2026", "is_tv": False, "index": 0, "file_count": 3},
            {"title": "Love Always", "year": "2025", "is_tv": False, "index": 1, "file_count": 1},
        ]
        kb = build_title_selection_keyboard(grouped, query_key="q123", page=1)
        # Should have 2 rows, one for each title
        self.assertEqual(len(kb.inline_keyboard), 2)
        btn1 = kb.inline_keyboard[0][0]
        self.assertIn("Love Always (2026)", btn1.text)
        self.assertEqual(btn1.callback_data, "sel_t:q123:0")

    def test_release_preview_keyboard_role_permission(self):
        # Regular user view
        user_kb = release_preview_keyboard("movie", 12345, back_page=1, is_admin=False)
        user_buttons = [btn.text for row in user_kb.inline_keyboard for btn in row]
        self.assertNotIn("🚀 Post to Updates Channel", user_buttons)
        self.assertNotIn("📢 Post to Public Channel", user_buttons)
        self.assertNotIn("📣 Broadcast to Users", user_buttons)
        self.assertIn("🔙 Back to Releases", user_buttons)

        # Admin view
        admin_kb = release_preview_keyboard("movie", 12345, back_page=1, is_admin=True)
        admin_buttons = [btn.text for row in admin_kb.inline_keyboard for btn in row]
        self.assertIn("🚀 Post to Updates Channel", admin_buttons)
        self.assertIn("📢 Post to Public Channel", admin_buttons)
        self.assertIn("📣 Broadcast to Users", admin_buttons)
        self.assertIn("🔙 Back to Releases", admin_buttons)

    def test_parse_inline_buttons(self):
        text_with_buttons = (
            "Check out this amazing movie!\n\n"
            "[🎬 Watch Now | https://t.me/imoviesmagic_bot?start=123] [📢 Channel | https://t.me/imoviesmagic]\n"
            "Join Discussion - https://t.me/imoviesgroup"
        )
        clean_text, rows = parse_inline_buttons(text_with_buttons)
        self.assertEqual(clean_text, "Check out this amazing movie!")
        self.assertEqual(len(rows), 2)
        # Row 1 has 2 buttons side by side
        self.assertEqual(len(rows[0]), 2)
        self.assertEqual(rows[0][0].text, "🎬 Watch Now")
        self.assertEqual(rows[0][0].url, "https://t.me/imoviesmagic_bot?start=123")
        self.assertEqual(rows[0][1].text, "📢 Channel")
        # Row 2 has 1 button
        self.assertEqual(len(rows[1]), 1)
        self.assertEqual(rows[1][0].text, "Join Discussion")
        self.assertEqual(rows[1][0].url, "https://t.me/imoviesgroup")

    def test_render_progress_bar(self):
        bar_50 = render_progress_bar(50, 100, length=10)
        self.assertIn("50.0%", bar_50)
        self.assertIn("█████░░░░░", bar_50)

    def test_screenshot_1_caption(self):
        meta = MediaMeta(
            title="The Holiday Spark",
            year="2026",
            overview="Romantic story",
            poster_url=None,
            media_type="movie",
            genres=["Romance"],
            languages=["English"],
            duration="1h 26mins",
        )
        caption = format_screenshot_1_caption(meta)
        self.assertIn("📺 TITLE : The Holiday Spark (2026)", caption)
        self.assertIn("🎬 TYPE : MOVIE", caption)
        self.assertIn("🍿 GENRE: #Romance 💕", caption)
        self.assertIn("🎧 LANGUAGE: #English", caption)
        self.assertIn("⏳ DURATION : 1h 26mins", caption)

    def test_screenshot_2_caption(self):
        meta = MediaMeta(
            title="Chaar Yaar",
            year="2026",
            overview="Four middle-class boys...",
            poster_url=None,
            media_type="tv",
            genres=["Drama"],
            languages=["Hindi"],
            duration="33 - 44mins",
            episode_count=8,
            season_number=1,
            release_date="2026-10-23",
            cast=["Prayrak Mehta", "Saqib Ayub"],
        )
        caption = format_screenshot_2_caption(meta)
        self.assertIn("⚡️ TITIL : Chaar Yaar S01 (𝟸𝟶𝟸𝟼)", caption)
        self.assertIn("🎬 TYPE : TV SERIES ( 8 Epsosides )", caption)
        self.assertIn("🍿 GENRE: #Drama 🎭", caption)
        self.assertIn("🎧 LANGUAGE : #Hindi", caption)
        self.assertIn("⏳ DURATION : 33 - 44mins", caption)
        self.assertIn("📅 RELEASE DATE : 23 October 2026", caption)
        self.assertIn("Cast: Prayrak Mehta, Saqib Ayub", caption)
        self.assertIn("ℹ️ Info via TMDB • No copyright infringement intended.", caption)

    def test_autofilter_caption_with_release_date_and_admin(self):
        meta = MediaMeta(
            title="Resident Evil",
            year="2026",
            overview="Deadly viral outbreak in Raccoon City...",
            poster_url=None,
            rating=7.3,
            genres=["Horror", "Science Fiction", "Adventure"],
            duration="1h 35mins",
            release_date="2026-10-21",
            cast=["Milla Jovovich", "Michelle Rodriguez"],
            languages=["English", "Hindi"],
        )

        # 1. Regular user caption
        user_caption = format_autofilter_caption(meta, file_count=9, is_admin=False)
        self.assertIn("🎬 **Resident Evil (2026)**", user_caption)
        self.assertIn("🌟 Rating: 7.3/10", user_caption)
        self.assertIn("🎭 **Genres:** Horror, Science Fiction, Adventure", user_caption)
        self.assertIn("📅 **Release Date:** 21 October 2026", user_caption)
        self.assertIn("⏳ **Duration:** 1h 35mins", user_caption)
        self.assertIn("📂 **Available Files:** 9 file(s) found in library.", user_caption)
        self.assertNotIn("📖 **Plot:**", user_caption)
        self.assertNotIn("👥 **Cast:**", user_caption)

        # 2. Admin caption: includes Plot, Cast, Languages
        admin_caption = format_autofilter_caption(meta, file_count=9, is_admin=True)
        self.assertIn("📅 **Release Date:** 21 October 2026", admin_caption)
        self.assertIn("📖 **Plot:** Deadly viral outbreak in Raccoon City...", admin_caption)
        self.assertIn("👥 **Cast:** Milla Jovovich, Michelle Rodriguez", admin_caption)

        # 3. Admin keyboard has posting buttons
        files = [
            {"_id": "f1", "file_name": "Resident.Evil.S01E01.1080p.mkv", "file_size": 1_000_000_000},
            {"_id": "f2", "file_name": "Resident.Evil.S01E02.720p.mkv", "file_size": 700_000_000},
        ]
        user_kb = build_autofilter_keyboard(files, "iMoviesMagicBot", query_key="q1", is_admin=False)
        user_btn_texts = [b.text for r in user_kb.inline_keyboard for b in r]
        self.assertNotIn("🚀 Post to Updates Channel", user_btn_texts)
        self.assertNotIn("📢 Post to Public Channel", user_btn_texts)
        self.assertEqual([b.text for b in user_kb.inline_keyboard[0]], ["📺 Select Season", "🎚️ Select Quality"])
        self.assertIn("Resident.Evil.S01E01.1080p.mkv", user_kb.inline_keyboard[1][0].text)

        admin_kb = build_autofilter_keyboard(files, "iMoviesMagicBot", query_key="q1", is_admin=True)
        admin_btn_texts = [b.text for r in admin_kb.inline_keyboard for b in r]
        self.assertIn("🚀 Post to Updates Channel", admin_btn_texts)
        self.assertIn("📢 Post to Public Channel", admin_btn_texts)

        # Clean caption (no file list clutter) + filename on buttons + top filter row + bottom pagination
        from autofilter_bot.bot.keyboards import (
            build_quality_picker_keyboard,
            build_season_picker_keyboard,
            collect_available_qualities,
            collect_available_seasons,
            filter_autofilter_files,
        )
        many_files = [
            {"_id": f"id{i}", "file_name": f"@ClipmateZone Panchayat (2026) S0{i%2+4}E0{i} {q} HEVC Hindi.mkv", "file_size": 1_500_000_000}
            for i, q in enumerate(["1080p", "720p", "480p", "1080p", "720p", "480p", "1080p", "720p", "480p"], start=1)
        ]
        cap_clean = format_autofilter_caption(meta, file_count=len(many_files), is_admin=True, page_files=many_files[:8], active_season=5)
        self.assertLessEqual(len(cap_clean), 1024)
        self.assertNotIn("**1.**", cap_clean)
        self.assertIn("🎯 **Filter:** Season 05", cap_clean)

        kb_paged = build_autofilter_keyboard(many_files, "iMoviesMagicBot", page=1, page_size=8, query_key="q1", season_filter=5)
        self.assertEqual(kb_paged.inline_keyboard[0][0].text, "📺 S05 ✓")
        self.assertIn("Panchayat (2026) S05E01 1080p", kb_paged.inline_keyboard[1][0].text)
        # Pagination sits below the 8 file rows (row index 9)
        self.assertEqual(kb_paged.inline_keyboard[9][-1].text, "Next ▶️")

        self.assertEqual(collect_available_seasons(many_files), [4, 5])
        self.assertEqual(collect_available_qualities(many_files), ["480P", "720P", "1080P"])
        s5_1080 = filter_autofilter_files(many_files, season=5, quality="1080P")
        self.assertGreaterEqual(len(s5_1080), 1)
        sk = build_season_picker_keyboard([4, 5], "q1", active_season=5)
        self.assertIn("✅ Season 5", [b.text for r in sk.inline_keyboard for b in r])
        qk = build_quality_picker_keyboard(["720P", "1080P"], "q1", active_quality="1080P")
        self.assertIn("✅ 1080P", [b.text for r in qk.inline_keyboard for b in r])

    def test_step2_edits_query_message_inplace(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from autofilter_bot.bot.autofilter import AUTOFILTER_RESULTS, render_selected_title

        def run_sync(coro):
            try:
                while True:
                    coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        meta = MediaMeta(id=1, title="Panchayat", year="2026", overview="Comedy", poster_url="https://image.tmdb.org/t/p/w500/p.jpg")
        AUTOFILTER_RESULTS["qk_inplace"] = {
            "grouped": [{
                "title": "Panchayat",
                "year": "2026",
                "season": 5,
                "is_tv": True,
                "files": [{"_id": "id1", "file_name": "Panchayat.S05E01.1080p.mkv", "file_size": 2_000_000_000}],
                "meta": meta,
            }],
            "query": "Panchayat",
            "title_page": 1,
            "active_idx": None,
            "user_id": 111,
            "reply_to_id": 10,
        }
        client = MagicMock()
        client.me = SimpleNamespace(username="IMDBReview_bot")
        client.send_photo = AsyncMock()
        client.send_message = AsyncMock()

        query = MagicMock()
        query.from_user = SimpleNamespace(id=111, username="u", first_name="U")
        query.answer = AsyncMock()
        query.message = MagicMock()
        query.message.photo = None
        query.message.chat = MagicMock(id=-1001, type=mock_enums.ChatType.SUPERGROUP)
        query.message.edit_text = AsyncMock()
        query.message.delete = AsyncMock()

        cfg = SimpleNamespace(
            tmdb_api_key="",
            file_bot_username="iMoviesMagic_Bot",
            admin_ids=[],
            auth_channels=[],
            default_thumbnail_path="",
            auto_delete_seconds=0,
        )
        db = MagicMock()
        db.save_user = AsyncMock()

        run_sync(render_selected_title(client, query, "qk_inplace", 0, cfg, db))
        query.message.edit_text.assert_awaited_once()
        sent_kb = query.message.edit_text.call_args.kwargs["reply_markup"]
        urls = [b.url for row in sent_kb.inline_keyboard for b in row if b.url]
        self.assertIn("https://t.me/iMoviesMagic_Bot?start=file_id1", urls)
        client.send_photo.assert_not_awaited()
        query.message.delete.assert_not_awaited()
        AUTOFILTER_RESULTS.pop("qk_inplace", None)

    def test_ordered_phrase_regex_search(self):
        query = "Love always"
        words = [re.escape(w) for w in query.split() if w]
        raw_pattern = r"(\b|[\.\+\-_])" + r".*[\s\.\+\-_]".join(words) + r"(\b|[\.\+\-_])"
        regex = re.compile(raw_pattern, flags=re.IGNORECASE)

        # Matching files
        self.assertTrue(bool(regex.search("Love.Always.2026.Hindi.720p.mkv")))
        self.assertTrue(bool(regex.search("Love Always (2025) 1080p.mkv")))
        self.assertTrue(bool(regex.search("[iMovies] Love Always 2026.mkv")))

        # Completely unrelated files must NOT match
        self.assertFalse(bool(regex.search("Lie to Me S01.mkv")))
        self.assertFalse(bool(regex.search("Anne Shirley S01.mkv")))
        self.assertFalse(bool(regex.search("Mothevari Love Story (2025).mkv")))
        self.assertFalse(bool(regex.search("Recipes For Love and Murder.mkv")))
        self.assertFalse(bool(regex.search("Always a Catch (2020).mkv")))
        self.assertFalse(bool(regex.search("Anyway Im Falling in Love With You.mkv")))

    def test_title_similarity_rejection(self):
        import difflib
        def _title_sim(target, candidate):
            t = re.sub(r"[^\w\s]", "", target.lower()).strip()
            c = re.sub(r"[^\w\s]", "", candidate.lower()).strip()
            if t == c:
                return 1.0
            return difflib.SequenceMatcher(None, t, c).ratio()

        target = "Love Always"
        dolly_parton = "CMA Presents I Will Always Love You: A Celebration of Dolly Parton"
        exact_match = "Love Always"

        self.assertLess(_title_sim(target, dolly_parton), 0.40)
        self.assertEqual(_title_sim(target, exact_match), 1.0)

    def test_channel_post_keyboards(self):
        # Test 4-button keyboard: must omit invalid/empty URLs
        kb1 = build_screenshot_1_keyboard(
            bot_username="iMoviesAutoFilterBot",
            query="Akka",
            updates_channel_link="https://t.me/imoviesmagic",
            group_1_url="https://t.me/moviegroup",
            group_2_url="",  # empty string
            season_number=1,
            trailer_url="https://youtube.com/watch?v=123",
        )
        self.assertEqual(len(kb1.inline_keyboard), 3)
        # Row 1 is getfile link to primary bot
        self.assertEqual(kb1.inline_keyboard[0][0].url, "https://t.me/iMoviesAutoFilterBot?start=getfile-Akka-S01")
        # Row 2 has [📢 Join Channel] and [👥 Join Group]
        self.assertEqual(len(kb1.inline_keyboard[1]), 2)
        self.assertEqual(kb1.inline_keyboard[1][0].text, "📢 Join Channel")
        self.assertEqual(kb1.inline_keyboard[1][0].url, "https://t.me/imoviesmagic")
        self.assertEqual(kb1.inline_keyboard[1][1].text, "👥 Join Group")
        self.assertEqual(kb1.inline_keyboard[1][1].url, "https://t.me/moviegroup")
        # Row 3 is trailer
        self.assertEqual(kb1.inline_keyboard[2][0].text, "▶️ Watch Trailer")

        # Test Screenshot 2 Keyboard for Public Channel:
        # ONLY:
        # Row 1: [🔔 Join Updates Channel] -> https://t.me/+cQxPLyBRxm0wNzM9
        # Row 2: [▶️ Watch Trailer] (if trailer available)
        kb2 = build_screenshot_2_keyboard(
            bot_username="iMoviesAutoFilterBot",
            query="Kappi Squad",
            updates_channel_link="https://t.me/+cQxPLyBRxm0wNzM9",
            group_1_url="https://t.me/moviegroup",
            season_number=1,
            trailer_url="https://youtube.com/watch?v=kappi",
        )
        self.assertEqual(len(kb2.inline_keyboard), 2)
        self.assertEqual(kb2.inline_keyboard[0][0].text, "🔔 Join Updates Channel")
        self.assertEqual(kb2.inline_keyboard[0][0].url, "https://t.me/+cQxPLyBRxm0wNzM9")
        self.assertEqual(kb2.inline_keyboard[1][0].text, "▶️ Watch Trailer")

        # Public Channel with no trailer has only 1 button
        kb2_notrailer = build_screenshot_2_keyboard(
            bot_username="iMoviesAutoFilterBot",
            query="Kappi Squad",
            updates_channel_link="https://t.me/+cQxPLyBRxm0wNzM9",
            trailer_url="",
        )
        self.assertEqual(len(kb2_notrailer.inline_keyboard), 1)
        self.assertEqual(kb2_notrailer.inline_keyboard[0][0].text, "🔔 Join Updates Channel")

    def test_season_grouping_and_share_button(self):
        grouped = [
            {"title": "Spartacus", "year": "2010", "season": 1, "is_tv": True, "file_count": 12, "index": 0},
            {"title": "Spartacus", "year": "2012", "season": 2, "is_tv": True, "file_count": 10, "index": 1},
            {"title": "Spartacus", "year": "1960", "season": None, "is_tv": False, "file_count": 1, "index": 2},
        ]
        kb = build_title_selection_keyboard(
            grouped,
            query_key="k1",
            page=1,
            bot_username="testbot",
            query_text="Spartacus",
        )
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn("📺 Spartacus S01 (2010) [12]", labels)
        self.assertIn("📺 Spartacus S02 (2012) [10]", labels)
        self.assertIn("🎬 Spartacus (1960)", labels)
        self.assertIn("↗️ Share Search", labels)

    def test_is_released_within_30_days_strict(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)

        meta_recent = MediaMeta(
            title="Recent Movie",
            year="2026",
            overview="Sample",
            poster_url=None,
            release_date=(now - timedelta(days=10)).strftime("%Y-%m-%d"),
        )
        self.assertTrue(is_released_within_days(meta_recent, days=30))

        meta_old = MediaMeta(
            title="The Dark Heaven",
            year="2026",
            overview="Sample",
            poster_url=None,
            release_date=(now - timedelta(days=47)).strftime("%Y-%m-%d"),
        )
        self.assertFalse(is_released_within_days(meta_old, days=30))

    def test_ttl_cache(self):
        cache = TTLCache(default_ttl_seconds=10)
        cache.set("foo", "bar")
        self.assertEqual(cache.get("foo"), "bar")
        self.assertIsNone(cache.get("nonexistent"))

    def test_stream_player_template_branding_removed(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        req_path = os.path.join(root_dir, "template", "req.html")
        with open(req_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Branding removed
        self.assertNotIn("LazyDeveloper", content)
        self.assertNotIn("LazyPrincess", content)
        self.assertNotIn("Logo-Lazydeveloperr", content)

        # Essential player features present
        self.assertIn("iMovies", content)
        self.assertIn("vlc://", content)
        self.assertIn("com.mxtech.videoplayer", content)
        self.assertIn("copyStreamLink", content)
        self.assertIn("<span>Join Telegram</span>", content)
        self.assertNotIn("Join Telegram @Imoviesmagic", content)
        self.assertIn("webkitAudioDecodedByteCount", content)
        self.assertIn("enableAacCompatMode", content)
        self.assertIn("openOutplayer", content)
        self.assertIn("Keyboard Shortcuts", content)
        self.assertIn("Plyr", content)

    def test_media_probe_and_transcode_helpers(self):
        from util.media_probe import (
            build_hls_playlist,
            build_hls_segment_cmd,
            build_subtitle_vtt_cmd,
            build_transcode_cmd,
            detect_mkv_audio_markers,
            parse_ffmpeg_probe_output,
            rank_sibling_quality_candidates,
        )

        sample_stderr = (
            "Input #0, matroska,webm, from 'http://127.0.0.1:8080/AgAD3y89967':\n"
            "  Duration: 02:28:11.07, start: 0.000000, bitrate: 2623 kb/s\n"
            "  Stream #0:0: Video: av1 (Main), yuv420p(tv), 1920x1080\n"
            "  Stream #0:1(hin): Audio: eac3, 48000 Hz, 5.1(side), fltp, 640 kb/s (default)\n"
            "    Metadata:\n"
            "      title : Hindi Dolby 5.1\n"
            "  Stream #0:2(eng): Audio: aac (LC), 48000 Hz, stereo, fltp\n"
            "  Stream #0:3(eng): Subtitle: subrip (default)\n"
            "  Stream #0:4(hin): Subtitle: hdmv_pgs_subtitle\n"
        )
        parsed = parse_ffmpeg_probe_output(sample_stderr)
        self.assertAlmostEqual(parsed["duration"], 8891.07, places=2)
        self.assertEqual(parsed["video_codec"], "av1")
        self.assertEqual(parsed["audio_codecs"], ["eac3", "aac"])
        self.assertTrue(parsed["needs_aac"])
        self.assertEqual(len(parsed["audio_tracks"]), 2)
        self.assertEqual(parsed["audio_tracks"][0]["lang"], "hin")
        self.assertIn("Hindi", parsed["audio_tracks"][0]["label"])
        self.assertEqual(parsed["audio_tracks"][1]["index"], 1)
        self.assertIn("English", parsed["audio_tracks"][1]["label"])
        self.assertEqual(len(parsed["subtitle_tracks"]), 2)
        self.assertTrue(parsed["subtitle_tracks"][0]["text_supported"])
        self.assertFalse(parsed["subtitle_tracks"][1]["text_supported"])

        mkv_header = b"\x1a\x45\xdf\xa3...V_AV1...A_EAC3..."
        mkv_info = detect_mkv_audio_markers(mkv_header)
        self.assertTrue(mkv_info["needs_aac"])
        self.assertEqual(mkv_info["video_codec"], "av1")

        cmd = build_transcode_cmd(
            "/usr/bin/ffmpeg",
            "http://127.0.0.1:8080/AgAD3y89967",
            start_sec=120.5,
            audio_index=1,
            video_codec_mode="copy",
            source_video_codec="hevc",
        )
        self.assertIn("-noaccurate_seek", cmd)
        self.assertIn("-ss", cmd)
        self.assertIn("120.500", cmd)
        self.assertIn("0:a:1", cmd)
        self.assertIn("-copyts", cmd)
        self.assertIn("-start_at_zero", cmd)
        self.assertIn("-c:v", cmd)
        self.assertIn("copy", cmd)
        self.assertIn("-tag:v", cmd)
        self.assertIn("hvc1", cmd)
        self.assertIn("aac", cmd)

        cmd_h264 = build_transcode_cmd(
            "/usr/bin/ffmpeg",
            "http://127.0.0.1:8080/AgAD3y89967",
            start_sec=30.0,
            audio_index=0,
            video_codec_mode="h264",
            max_height=480,
            source_video_codec="hevc",
        )
        self.assertIn("libx264", cmd_h264)
        self.assertIn("yuv420p", cmd_h264)
        self.assertIn("-threads", cmd_h264)
        self.assertIn("scale=-2:480:flags=fast_bilinear", cmd_h264)
        self.assertNotIn("-noaccurate_seek", cmd_h264)

        m3u8 = build_hls_playlist(
            25.0,
            "/hls/AgAD3y89967/seg",
            segment_seconds=10,
            audio_index=1,
            video_codec_mode="h264",
            height=360,
        )
        self.assertIn("#EXTM3U", m3u8)
        self.assertIn("#EXT-X-PLAYLIST-TYPE:VOD", m3u8)
        self.assertIn("/hls/AgAD3y89967/seg/0.ts?a=1&v=h264&h=360", m3u8)
        self.assertIn("/hls/AgAD3y89967/seg/2.ts?a=1&v=h264&h=360", m3u8)
        self.assertIn("#EXT-X-ENDLIST", m3u8)

        hls_seg_copy = build_hls_segment_cmd(
            "/usr/bin/ffmpeg",
            "http://127.0.0.1:8080/AgAD3y89967",
            20.0,
            10.0,
            audio_index=0,
            source_video_codec="hevc",
            video_codec_mode="copy",
        )
        self.assertIn("hevc_mp4toannexb", hls_seg_copy)
        self.assertIn("-output_ts_offset", hls_seg_copy)
        self.assertIn("20.000", hls_seg_copy)
        self.assertIn("mpegts", hls_seg_copy)

        hls_seg_h264 = build_hls_segment_cmd(
            "/usr/bin/ffmpeg",
            "http://127.0.0.1:8080/AgAD3y89967",
            10.0,
            10.0,
            audio_index=1,
            source_video_codec="hevc",
            video_codec_mode="h264",
            max_height=360,
        )
        self.assertIn("libx264", hls_seg_h264)
        self.assertIn("scale=-2:360:flags=fast_bilinear", hls_seg_h264)
        self.assertIn("0:a:1?", hls_seg_h264)

        sub_cmd = build_subtitle_vtt_cmd("/usr/bin/ffmpeg", "http://127.0.0.1:8080/AgAD3y89967", sub_index=2)
        self.assertIn("0:s:2", sub_cmd)
        self.assertIn("webvtt", sub_cmd)

        siblings = rank_sibling_quality_candidates(
            "Ramayana (2026) S01E02 1080p HDRip Hindi.mkv",
            [
                {"_id": "fid720", "file_name": "Ramayana (2026) S01E02 720p HDRip Hindi.mkv", "file_size": 1_200_000_000},
                {"_id": "fid480", "file_name": "Ramayana (2026) S01E02 480p WebRip.mkv", "file_size": 500_000_000},
                {"_id": "ep1_wrong", "file_name": "Ramayana (2026) S01E01 480p WebRip.mkv", "file_size": 480_000_000},
            ],
            current_size=3_900_000_000,
        )
        self.assertEqual([s["quality"] for s in siblings], ["1080p", "720p", "480p"])
        self.assertTrue(siblings[0]["current"])
        self.assertEqual(siblings[1]["file_id"], "fid720")
        self.assertEqual(siblings[2]["file_id"], "fid480")

    def test_channel_poster_slug_and_markup(self):
        from autofilter_bot.bot.keyboards import generate_getfile_slug
        from autofilter_bot.bot.channel_poster import _markup_to_botapi_dict

        long_slug = generate_getfile_slug("A" * 100, season_number=5)
        self.assertLessEqual(len(f"getfile-{long_slug}"), 64)
        self.assertTrue(long_slug.endswith("-S05"))

        mk = MockMarkup([[MockButton("Click", url="https://t.me/imoviesmagic"), MockButton("CB", callback_data="x")]])
        botapi = _markup_to_botapi_dict(mk)
        self.assertEqual(botapi["inline_keyboard"][0][0]["url"], "https://t.me/imoviesmagic")
        self.assertEqual(botapi["inline_keyboard"][0][1]["callback_data"], "x")

    def test_dl_template_branding_removed(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dl_path = os.path.join(root_dir, "template", "dl.html")
        with open(dl_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Branding removed
        self.assertNotIn("LazyDeveloper", content)
        self.assertNotIn("LazyPrincess", content)
        self.assertNotIn("Logo-Lazydeveloperr", content)

        # Essential download features present
        self.assertIn("iMovies", content)
        self.assertIn("copyDownloadUrl", content)
        self.assertIn("Download File", content)

    def test_force_sub_and_join_requests(self):
        import time as _t
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from autofilter_bot.bot.force_sub import (
            get_force_sub_targets,
            has_join_request,
            is_subscribed_to_target,
            record_join_request,
            _join_requests,
            _force_sub_chat_ref_for,
            _force_sub_join_url_for,
        )
        from autofilter_bot.config import Config
        from autofilter_bot.core.database import Database

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        cfg = Config(
            api_id=123,
            api_hash="hash",
            bot_token="token",
            file_bot_username="bot",
            database_uri="uri",
            database_name="db",
            collection_name="col",
            admin_ids=frozenset([849188964]),
            log_channel=-100,
            update_channel=-1002025864946,
            public_channel=-1004277825107,
            library_channels=frozenset([-100]),
            tmdb_api_key="key",
            updates_channel_link="link",
            updates_channel_invite_link="https://t.me/+cQxPLyBRxm0wNzM9",
            movie_group_1_url="grp",
            movie_group_2_url="",
            auth_channels=(-1002025864946, "@imoviesmagic"),
            auth_channel_invite_urls=("https://t.me/+cQxPLyBRxm0wNzM9", ""),
        )

        targets = get_force_sub_targets(cfg)
        self.assertEqual(len(targets), 2)
        self.assertEqual(targets[0]["ref"], -1002025864946)
        self.assertEqual(targets[0]["url"], "https://t.me/+cQxPLyBRxm0wNzM9")
        self.assertEqual(targets[1]["ref"], "@imoviesmagic")

        # Test URL and ref parsing helpers
        self.assertEqual(_force_sub_chat_ref_for("-1002025864946"), -1002025864946)
        self.assertEqual(_force_sub_chat_ref_for("@imoviesmagic"), "@imoviesmagic")
        self.assertEqual(_force_sub_chat_ref_for("https://t.me/imoviesmagic"), "@imoviesmagic")
        self.assertIsNone(_force_sub_chat_ref_for("https://t.me/+cQxPLyBRxm0wNzM9"))
        self.assertEqual(_force_sub_join_url_for("@imoviesmagic"), "https://t.me/imoviesmagic")

        # 1. Pending join request must remain valid even after >300s (TTL=0 default)
        _join_requests.clear()
        record_join_request(user_id=999, chat_id=-1002025864946)
        self.assertIn(-1002025864946, _join_requests.get(999, {}))
        self.assertNotIn(-999999999999, _join_requests.get(999, {}))
        _join_requests[999][-1002025864946] = _t.time() - 86400  # 24h old
        with patch.dict(os.environ, {"FORCE_SUB_REQUEST_TTL_HOURS": "0"}, clear=False):
            self.assertTrue(run_sync(has_join_request(999, -1002025864946)))

        # 2. When Telegram reports LEFT for a still-pending user, keep request and authorize True
        client = MagicMock()
        client.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=mock_enums.ChatMemberStatus.LEFT))
        t_priv = {"index": 0, "raw": "-1002025864946", "ref": -1002025864946, "url": "https://t.me/+cQxPLyBRxm0wNzM9"}
        with patch.dict(os.environ, {"FORCE_SUB_REQUEST_TTL_HOURS": "0"}, clear=False):
            self.assertTrue(run_sync(is_subscribed_to_target(client, 999, t_priv)))
        self.assertIn(-1002025864946, _join_requests.get(999, {}))

        # 3. When Telegram reports BANNED, purge stale request and reject False
        client.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=mock_enums.ChatMemberStatus.BANNED))
        self.assertFalse(run_sync(is_subscribed_to_target(client, 999, t_priv)))
        self.assertNotIn(-1002025864946, _join_requests.get(999, {}))

        # 4. Persistent DB join_reqs doc stays valid indefinitely when max_age_seconds=0
        from datetime import datetime, timezone, timedelta
        db_obj = Database("mongodb://localhost:27017", "test", "files")
        fake_col = MagicMock()
        fake_col.find_one = AsyncMock(return_value={"_id": "1", "user_id": 888, "chat_id": -1002025864946, "requested_at": datetime.now(timezone.utc) - timedelta(days=7)})
        fake_col.delete_one = AsyncMock()
        db_obj._db = MagicMock()
        db_obj._db.__getitem__ = MagicMock(return_value=fake_col)
        self.assertTrue(run_sync(db_obj.has_join_request(888, -1002025864946, max_age_seconds=0)))
        fake_col.delete_one.assert_not_awaited()

    def test_secondary_bot_auth_targets(self):
        import time as _t
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from autofilter_bot.bot.force_sub import record_join_request, _join_requests
        from utils import (
            _SECONDARY_JOIN_REQUESTS,
            get_auth_targets,
            has_secondary_join_req,
            is_subscribed_to_channel,
            record_secondary_join_req,
        )

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        targets = get_auth_targets()
        self.assertIsInstance(targets, list)

        # Secondary join request persists past 300s when TTL=0
        _SECONDARY_JOIN_REQUESTS.clear()
        _join_requests.clear()
        record_secondary_join_req(777, -1002025864946)
        _SECONDARY_JOIN_REQUESTS[777][-1002025864946] = _t.time() - 7200  # 2h ago
        with patch.dict(os.environ, {"FORCE_SUB_REQUEST_TTL_HOURS": "0"}, clear=False):
            self.assertTrue(has_secondary_join_req(777, -1002025864946))
            self.assertFalse(has_secondary_join_req(777, -999999999999))

        # Cross-bot fallback: request recorded on Primary Bot is visible to Secondary Bot
        record_join_request(666, -1004277825107)
        with patch.dict(os.environ, {"FORCE_SUB_REQUEST_TTL_HOURS": "0"}, clear=False):
            self.assertTrue(has_secondary_join_req(666, -1004277825107))

        # Secondary LEFT status preserves pending request and passes auth; BANNED purges & blocks
        bot = MagicMock()
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=mock_enums.ChatMemberStatus.LEFT))
        t_priv = {"index": 0, "raw": "-1002025864946", "ref": -1002025864946, "url": "https://t.me/+x"}
        with patch.dict(os.environ, {"FORCE_SUB_REQUEST_TTL_HOURS": "0"}, clear=False):
            self.assertTrue(run_sync(is_subscribed_to_channel(bot, 777, t_priv)))
        bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=mock_enums.ChatMemberStatus.BANNED))
        self.assertFalse(run_sync(is_subscribed_to_channel(bot, 777, t_priv)))
        self.assertNotIn(-1002025864946, _SECONDARY_JOIN_REQUESTS.get(777, {}))

    def test_group_files_by_title(self):
        from autofilter_bot.bot.autofilter import group_files_by_title
        files = [
            {"file_name": "Inception.2010.1080p.mkv", "file_size": 2000000},
            {"file_name": "Inception.2010.720p.mkv", "file_size": 1000000},
            {"file_name": "Interstellar.2014.1080p.mkv", "file_size": 3000000},
        ]
        grouped = group_files_by_title(files, "Inception")
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["title"], "Inception")
        self.assertEqual(grouped[0]["file_count"], 2)

        # Query with explicit season (e.g. "Panchayat S05") must match S05E01 / _S05_E01_ and exclude S04
        tv_files = [
            {"file_name": "Panchayat.S05E01.2025.720p.mkv", "file_size": 500_000_000},
            {"file_name": "Panchayat_S05_E02_2025_1080p.mkv", "file_size": 900_000_000},
            {"file_name": "Panchayat.S04E01.2024.720p.mkv", "file_size": 500_000_000},
        ]
        grouped_s05 = group_files_by_title(tv_files, "Panchayat S05")
        self.assertEqual(len(grouped_s05), 1)
        self.assertEqual(grouped_s05[0]["title"], "Panchayat")
        self.assertEqual(grouped_s05[0]["season"], 5)
        self.assertEqual(grouped_s05[0]["file_count"], 2)

    def test_format_file_caption_prefix_and_sanitization(self):
        import utils
        from utils import format_file_caption

        brand = f"@{utils.MAIN_CHANNEL_USRNM}"
        # Custom template should normalize other handles (including old @Imoviesmagic) to brand (@BotsXP) inline before file name
        cap1 = format_file_caption(
            "Movie.mkv",
            "1.20 GB",
            "Uploaded by @OtherChannel\nsent via @SpamBot\n@Imoviesmagic Movie 2026",
            template="🎦 <b>File Name:</b> <i>{file_caption}</i>\n⚙️ {file_size}",
        )
        self.assertTrue(cap1.startswith(f"🎦 <b>File Name:</b> <i>{brand} "))
        self.assertNotIn("@OtherChannel", cap1)
        self.assertNotIn("@Imoviesmagic", cap1)
        self.assertNotIn("sent via", cap1)

        # File-name-only template should place brand inline before file_name
        cap_fn = format_file_caption(
            "Movie.mkv",
            "1.20 GB",
            None,
            template="🎦 {file_name} ({file_size})",
        )
        self.assertEqual(cap_fn, f"🎦 {brand} Movie.mkv (1.20 GB)")

        # Already starting with [@BotsXP] should not prepend a duplicate brand
        cap2 = format_file_caption(
            "Movie.mkv",
            "1.20 GB",
            f"[{brand}] Movie.mkv",
            template="🎦 {file_caption} ({file_size})",
        )
        self.assertEqual(cap2.lower().count(brand.lower()), 1)
        self.assertEqual(cap2, f"🎦 [{brand}] Movie.mkv (1.20 GB)")

    def test_stream_range_chunk_calculation(self):
        from util.range_utils import calculate_range_chunks, select_chunk_size

        self.assertEqual(select_chunk_size(2), 4096)
        self.assertEqual(select_chunk_size(65536), 65536)
        self.assertEqual(select_chunk_size(200000), 262144)
        self.assertEqual(select_chunk_size(5_000_000), 1024 * 1024)

        chunk = 1024 * 1024
        # Single-byte range at 0-0 (must produce part_count=1, req_length=1)
        f, u, off, cut1, cut2, req_len, parts, has_r = calculate_range_chunks(10_000_000, slice(0, 1), chunk)
        self.assertEqual((f, u, off, cut1, cut2, req_len, parts, has_r), (0, 0, 0, 0, 1, 1, 1, True))

        # Exact boundary range 1048576-1048576
        f, u, off, cut1, cut2, req_len, parts, has_r = calculate_range_chunks(10_000_000, slice(chunk, chunk + 1), chunk)
        self.assertEqual((f, u, off, cut1, cut2, req_len, parts, has_r), (chunk, chunk, chunk, 0, 1, 1, 1, True))

        # Full file without Range header
        f, u, off, cut1, cut2, req_len, parts, has_r = calculate_range_chunks(2_500_000, slice(None, None), chunk)
        self.assertEqual((f, u, off, req_len, parts, has_r), (0, 2_499_999, 0, 2_500_000, 3, False))

    def test_group_requester_restriction(self):
        from unittest.mock import AsyncMock
        from autofilter_bot.bot.autofilter import AUTOFILTER_RESULTS, _check_group_requester

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        AUTOFILTER_RESULTS["grp_1"] = {"user_id": 111}

        # Non-owner clicking in group -> blocked with popup
        q_other = MagicMock()
        q_other.from_user = MagicMock(id=222)
        q_other.message = MagicMock()
        q_other.message.chat = MagicMock(type=mock_enums.ChatType.GROUP)
        q_other.answer = AsyncMock()
        allowed_other = run_sync(_check_group_requester(q_other, "grp_1"))
        self.assertFalse(allowed_other)
        q_other.answer.assert_awaited_once_with("This is not your request. Send your own.", show_alert=True)

        # Owner clicking in group -> allowed
        q_owner = MagicMock()
        q_owner.from_user = MagicMock(id=111)
        q_owner.message = MagicMock()
        q_owner.message.chat = MagicMock(type=mock_enums.ChatType.SUPERGROUP)
        q_owner.answer = AsyncMock()
        allowed_owner = run_sync(_check_group_requester(q_owner, "grp_1"))
        self.assertTrue(allowed_owner)
        q_owner.answer.assert_not_awaited()

        # Recovered via reply_to_message after cache clear
        AUTOFILTER_RESULTS.pop("grp_1", None)
        q_reply = MagicMock()
        q_reply.from_user = MagicMock(id=333)
        q_reply.message = MagicMock()
        q_reply.message.chat = MagicMock(type=mock_enums.ChatType.GROUP)
        q_reply.message.reply_to_message = MagicMock(from_user=MagicMock(id=111))
        q_reply.answer = AsyncMock()
        self.assertFalse(run_sync(_check_group_requester(q_reply, "grp_1")))
        q_reply.answer.assert_awaited_once()

        # Private chat -> always allowed
        q_pm = MagicMock()
        q_pm.from_user = MagicMock(id=333)
        q_pm.message = MagicMock()
        q_pm.message.chat = MagicMock(type=mock_enums.ChatType.PRIVATE)
        q_pm.answer = AsyncMock()
        self.assertTrue(run_sync(_check_group_requester(q_pm, "grp_1")))

    def test_session_health_checks(self):
        from util.session_health import is_session_healthy

        # Disconnected client -> unhealthy
        c1 = MagicMock(is_connected=False)
        self.assertFalse(is_session_healthy(c1))

        # Connected client with dead recv_task -> unhealthy
        c2 = MagicMock(is_connected=True)
        c2.session = MagicMock(
            connection=object(),
            ping_task=MagicMock(done=MagicMock(return_value=False)),
            recv_task=MagicMock(done=MagicMock(return_value=True)),
        )
        self.assertFalse(is_session_healthy(c2))

        # Connected client with active connection and running tasks -> healthy
        c3 = MagicMock(is_connected=True)
        c3.session = MagicMock(
            connection=object(),
            ping_task=MagicMock(done=MagicMock(return_value=False)),
            recv_task=MagicMock(done=MagicMock(return_value=False)),
        )
        c3.updates_watchdog_task = MagicMock(done=MagicMock(return_value=False))
        c3.dispatcher = MagicMock(handler_worker_tasks=[MagicMock(done=MagicMock(return_value=False))])
        self.assertTrue(is_session_healthy(c3))

        # Dead updates_watchdog_task -> unhealthy
        c4 = MagicMock(is_connected=True, session=c3.session, dispatcher=c3.dispatcher)
        c4.updates_watchdog_task = MagicMock(done=MagicMock(return_value=True))
        self.assertFalse(is_session_healthy(c4))

    def test_updates_channel_join_url_resolution(self):
        from types import SimpleNamespace
        from autofilter_bot.bot.channel_poster import resolve_updates_channel_join_url

        # Prefer PRIMARY_AUTH_CHANNEL_INVITE_URLS over self-loop updates_channel_invite_link
        cfg1 = SimpleNamespace(
            updates_channel_invite_link="https://t.me/+cQxPLyBRxm0wNzM9",
            updates_channel_link="https://t.me/imoviesmagic",
            auth_channel_invite_urls=("https://t.me/imoviesmagic",),
        )
        self.assertEqual(resolve_updates_channel_join_url(cfg1), "https://t.me/imoviesmagic")

        # Skip URL matching updates_channel_invite_link and select the next URL
        cfg2 = SimpleNamespace(
            updates_channel_invite_link="https://t.me/+cQxPLyBRxm0wNzM9",
            updates_channel_link="https://t.me/fallback",
            auth_channel_invite_urls=("https://t.me/+cQxPLyBRxm0wNzM9", "https://t.me/+anotherChannel"),
        )
        self.assertEqual(resolve_updates_channel_join_url(cfg2), "https://t.me/+anotherChannel")

        # Fall back to updates_channel_link if auth_channel_invite_urls only has the same channel invite
        cfg3 = SimpleNamespace(
            updates_channel_invite_link="https://t.me/+cQxPLyBRxm0wNzM9",
            updates_channel_link="https://t.me/imoviesmagic",
            auth_channel_invite_urls=("https://t.me/+cQxPLyBRxm0wNzM9",),
        )
        self.assertEqual(resolve_updates_channel_join_url(cfg3), "https://t.me/imoviesmagic")

    def test_partial_title_fallback_search(self):
        from autofilter_bot.core.cache import SEARCH_CACHE
        from autofilter_bot.core.database import Database, generate_fallback_queries

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        # 1. Explicit colon subtitle works even on normal user queries
        cands_colon = generate_fallback_queries("Maatrubhumi: May War Rest in Peace", allow_subtitle_fallback=False)
        self.assertEqual(cands_colon[0], "Maatrubhumi")

        # 2. Normal user searches (allow_subtitle_fallback=False) MUST NOT drop sequel/trailing words
        self.assertEqual(generate_fallback_queries("Drishyam 3", allow_subtitle_fallback=False), [])
        cands_love = generate_fallback_queries("Love Story", allow_subtitle_fallback=False)
        self.assertNotIn("Love", cands_love)
        self.assertEqual(cands_love, ["LoveStory"])

        # 3. Deep-link fallback protects sequel numbers & ambiguous short words
        self.assertEqual(generate_fallback_queries("Border 2", allow_subtitle_fallback=True), [])
        self.assertNotIn("Love", generate_fallback_queries("Love Forever", allow_subtitle_fallback=True))
        cands_pushpa = generate_fallback_queries("Pushpa 2 The Rule", allow_subtitle_fallback=True)
        self.assertIn("Pushpa 2", cands_pushpa)
        self.assertNotIn("Pushpa", cands_pushpa)

        # 4. Slugified getfile- query without colon resolves down to main title + keeps S01
        cands_slug = generate_fallback_queries("Maatrubhumi May War Rest in Peace", allow_subtitle_fallback=True)
        self.assertIn("Maatrubhumi", cands_slug)
        cands_tv = generate_fallback_queries("Akka The Untold Story S01", allow_subtitle_fallback=True)
        self.assertIn("Akka S01", cands_tv)
        cands_stop = generate_fallback_queries("The Red Sky", allow_subtitle_fallback=True)
        self.assertNotIn("The", cands_stop)

        # 5. Compound word collapse ("Maatru Bhumi" -> "MaatruBhumi")
        cands_joined = generate_fallback_queries("Maatru Bhumi", allow_subtitle_fallback=False)
        self.assertIn("MaatruBhumi", cands_joined)

        # 6. Database.search_files_with_fallback uses single-anchor $text lookup + year filter (only 2 DB queries, not 16!)
        SEARCH_CACHE.clear()
        recorded_filters = []

        class FakeCursor:
            def __init__(self, docs):
                self._docs = docs

            def sort(self, *args, **kwargs):
                return self

            def limit(self, *args, **kwargs):
                return self

            async def to_list(self, length=200):
                return self._docs

        class FakeFilesCol:
            def find(self, flt):
                recorded_filters.append(flt)
                ts = (flt.get("$text") or {}).get("$search", "")
                if ts == '"Maatrubhumi"':
                    return FakeCursor([
                        {"file_name": "MaatruBhumi (2026) Hindi HDTC 1080p x264 AAC CineVood mkv"},
                        {"file_name": "Maatrubhumi (1953) Classic HDRip mkv"},
                    ])
                return FakeCursor([])

        db = Database("mongodb://localhost:27017", "test", "files")
        db._db = MagicMock()
        db._db.__getitem__ = MagicMock(return_value=FakeFilesCol())

        files, matched = run_sync(
            db.search_files_with_fallback(
                "Maatrubhumi May War Rest in Peace",
                allow_subtitle_fallback=True,
                target_year="2026",
            )
        )
        # Only 2 DB queries total ($text full -> $text anchor), NOT 16 full-collection scans!
        self.assertEqual(len(recorded_filters), 2)
        self.assertIn("$text", recorded_filters[0])
        self.assertEqual(recorded_filters[1]["$text"]["$search"], '"Maatrubhumi"')
        self.assertEqual(matched, "Maatrubhumi")
        # Year filter kept 2026 and dropped 1953
        self.assertEqual(len(files), 1)
        self.assertIn("2026", files[0]["file_name"])

        # Unreleased 2026 movie ("Toxic 2026") must NOT return unrelated 2015 "Toxic"
        SEARCH_CACHE.clear()

        class FakeYearCol:
            def find(self, flt):
                ts = (flt.get("$text") or {}).get("$search", "")
                if ts == '"Toxic"':
                    return FakeCursor([{"file_name": "Toxic (2015) Hindi 720p mkv"}])
                return FakeCursor([])

        db._db.__getitem__ = MagicMock(return_value=FakeYearCol())
        files_unrel, _ = run_sync(
            db.search_files_with_fallback(
                "Toxic A Fairy Tale for Grown Ups",
                allow_subtitle_fallback=True,
                target_year="2026",
            )
        )
        self.assertEqual(files_unrel, [])

        # Missing $text index (code 27) gracefully flips _text_index_available=False and falls back to regex
        SEARCH_CACHE.clear()

        class NoTextIdxCol:
            def find(self, flt):
                if "$text" in flt:
                    err = Exception("text index required for $text query")
                    err.code = 27
                    raise err
                return FakeCursor([{"file_name": "Drishyam 3 2026 mkv"}])

        db2 = Database("mongodb://localhost:27017", "test", "files")
        db2._db = MagicMock()
        db2._db.__getitem__ = MagicMock(return_value=NoTextIdxCol())
        files_notext, _ = run_sync(db2.search_files_with_fallback("Drishyam 3"))
        self.assertFalse(db2._text_index_available)
        self.assertEqual(len(files_notext), 1)

        # Year slug encoding on Updates Channel button stays <= 64 chars
        kb_yr = build_screenshot_1_keyboard(
            bot_username="IMDBReview_bot",
            query="Maatrubhumi: May War Rest in Peace",
            year="2026",
        )
        url_yr = kb_yr.inline_keyboard[0][0].url
        start_val = url_yr.split("?start=", 1)[1]
        self.assertLessEqual(len(start_val), 64)
        self.assertTrue(start_val.endswith("--2026"))

        # Ensure session-recovery regex parses matched title cleanly from both raw markdown and rendered text
        for header in (
            "🔍 **Search Results for:** `Maatrubhumi`\n*(Showing closest library match for `Maatrubhumi May War Rest in Peace`)*",
            "🔍 Search Results for: Maatrubhumi\n(Showing closest library match for Maatrubhumi May War Rest in Peace)",
        ):
            m = re.search(r"Search Results for:\*{0,2}\s*`?([^`\n]+?)`?(?:\n|$)", header, re.IGNORECASE)
            self.assertIsNotNone(m)
            self.assertEqual(m.group(1).strip(), "Maatrubhumi")

    def test_search_ui_loader_and_formatters(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from util.search_ui import (
            SearchLoader,
            format_primary_not_found_text,
            format_primary_results_text,
            format_search_frame,
            format_secondary_not_found_text,
            format_secondary_results_caption,
        )

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        # HTML-escaped frames across stages
        f0 = format_search_frame("Tom & Jerry <2026>", 0)
        f1 = format_search_frame("Maatrubhumi", 1)
        self.assertIn("Tom &amp; Jerry &lt;2026&gt;", f0)
        self.assertIn("🎬", f0)
        self.assertIn("🍿", f1)

        # Primary results card still parses via Step 1 session-recovery regex
        p_txt = format_primary_results_text("Maatrubhumi", "Maatrubhumi May War Rest in Peace", 1, 4)
        self.assertIn("Closest library match", p_txt)
        m = re.search(r"Search Results for:\*{0,2}\s*`?([^`\n]+?)`?(?:\n|$)", p_txt, re.IGNORECASE)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1).strip(), "Maatrubhumi")

        self.assertIn("Oops! No files found", format_primary_not_found_text("Drishyam 3"))
        self.assertIn("Files Ready", format_secondary_results_caption("Panchayat S05", 10))
        self.assertIn("couldn't find", format_secondary_not_found_text("Shashwat", "Drishyam 3"))

        client = MagicMock()
        client.send_chat_action = AsyncMock()

        loader_msg = MagicMock()
        loader_msg.edit_text = AsyncMock(return_value=loader_msg)
        loader_msg.delete = AsyncMock()

        target_msg = MagicMock()
        target_msg.chat = SimpleNamespace(id=-100123)
        target_msg.reply_text = AsyncMock(return_value=loader_msg)

        scheduled_coros = []

        class FakeTask:
            def __init__(self):
                self._done = False
                self.cancelled = False

            def done(self):
                return self._done

            def cancel(self):
                self.cancelled = True
                self._done = True

        fake_task = FakeTask()

        def fake_create_task(coro):
            scheduled_coros.append(coro)
            return fake_task

        loader = SearchLoader(client, target_msg, "Maatrubhumi", step_interval=0.01, max_updates=2)
        with patch("util.search_ui.asyncio.create_task", side_effect=fake_create_task):
            run_sync(loader.start())

        client.send_chat_action.assert_awaited_once()
        target_msg.reply_text.assert_awaited_once()
        self.assertEqual(len(scheduled_coros), 1)

        # Drive the animation coroutine cleanly without event-loop socketpair
        with patch("util.search_ui.asyncio.sleep", new=AsyncMock(return_value=None)):
            run_sync(scheduled_coros[0])
        self.assertEqual(loader_msg.edit_text.await_count, 2)

        res = run_sync(loader.finish_with_text("Done Card"))
        self.assertIs(res, loader_msg)
        self.assertTrue(fake_task.cancelled)
        self.assertEqual(loader_msg.edit_text.await_args.kwargs["text"], "Done Card")
        loader_msg.delete.assert_not_awaited()

        # Cleanup cancels background animation and deletes temporary loader message
        scheduled_coros.clear()
        fake_task2 = FakeTask()
        loader2 = SearchLoader(client, target_msg, "Panchayat", step_interval=0.5, max_updates=2)
        with patch("util.search_ui.asyncio.create_task", side_effect=lambda c: (scheduled_coros.append(c), fake_task2)[1]):
            run_sync(loader2.start())
        for c in scheduled_coros:
            c.close()
        run_sync(loader2.cleanup())
        self.assertTrue(fake_task2.cancelled)
        loader_msg.delete.assert_awaited_once()

        # Group mode (max_updates=0, send_typing=False) skips typing action & animation edits
        client.send_chat_action.reset_mock()
        loader_msg.edit_text.reset_mock()
        loader_msg.delete.reset_mock()
        target_msg.reply_text.reset_mock()
        grp_loader = SearchLoader(client, target_msg, "Viswaram", max_updates=0, send_typing=False)
        with patch("util.search_ui.asyncio.create_task") as ct_mock:
            run_sync(grp_loader.start())
            ct_mock.assert_not_called()
        client.send_chat_action.assert_not_awaited()

        # FloodWait during finish_with_text backs off and retries edit cleanly
        from pyrogram.errors import FloodWait
        fw_err = FloodWait(value=1)
        loader_msg.edit_text = AsyncMock(side_effect=[fw_err, loader_msg])
        with patch("util.search_ui.asyncio.sleep", new=AsyncMock(return_value=None)) as sl_mock:
            out_fw = run_sync(grp_loader.finish_with_text("Recovered Card"))
        self.assertIs(out_fw, loader_msg)
        sl_mock.assert_awaited_once()

        # Primary Bot replies with No files found even inside GROUP chats (never silent cleanup)
        from pyrogram.enums import ChatType
        from autofilter_bot.bot.autofilter import process_search_query
        from autofilter_bot.config import Config

        cfg = Config(
            api_id=1, api_hash="x", bot_token="123:abc", file_bot_username="filebot",
            database_uri="mongodb://localhost", database_name="db", collection_name="files",
            admin_ids=frozenset(), log_channel=None, update_channel=None, public_channel=None,
            library_channels=frozenset(), tmdb_api_key="", updates_channel_link="",
            updates_channel_invite_link="", movie_group_1_url="", movie_group_2_url="",
            auto_delete_seconds=300,
        )
        grp_msg = MagicMock()
        grp_msg.id = 777
        grp_msg.chat = SimpleNamespace(id=-100999, type=ChatType.GROUP, title="Movies Search Group")
        grp_msg.from_user = SimpleNamespace(id=42, username="u", first_name="Sunny", is_bot=False)
        grp_msg.sender_chat = None
        sent_loader = MagicMock()
        sent_loader.chat = grp_msg.chat
        sent_loader.id = 778
        sent_loader.edit_text = AsyncMock(return_value=sent_loader)
        sent_loader.delete = AsyncMock()
        grp_msg.reply_text = AsyncMock(return_value=sent_loader)

        mock_db = MagicMock()
        mock_db.is_known_user = AsyncMock(return_value=True)
        mock_db.save_user = AsyncMock()
        mock_db.search_files_with_fallback = AsyncMock(return_value=([], "lagna kallol marathi"))

        del_coros = []
        with patch("autofilter_bot.bot.autofilter.asyncio.create_task", side_effect=lambda c: (del_coros.append(c), fake_task2)[1]):
            run_sync(process_search_query(client, grp_msg, "lagna kallol marathi", cfg, mock_db))
        for c in del_coros:
            c.close()

        sent_loader.delete.assert_not_awaited()
        sent_loader.edit_text.assert_awaited()
        self.assertIn("No files found", sent_loader.edit_text.await_args.kwargs["text"])
        self.assertEqual(len(del_coros), 1)

    def test_runtime_config_and_admin_only_ad_gating(self):
        from unittest.mock import AsyncMock, patch
        from util import runtime_config

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        runtime_config.reset_runtime_state_for_tests()
        admins = {101}
        with patch.object(runtime_config, "get_runtime_db", return_value=None):
            # Default: ads_enabled=True, ads_admin_only=True -> ONLY admins see ads
            self.assertTrue(run_sync(runtime_config.should_gate_user_with_ads(101, admin_ids=admins, is_prime=False)))
            self.assertFalse(run_sync(runtime_config.should_gate_user_with_ads(202, admin_ids=admins, is_prime=False)))

            # Flip to Live All Users
            run_sync(runtime_config.update_runtime_config({"ads_admin_only": False}))
            self.assertFalse(run_sync(runtime_config.should_gate_user_with_ads(101, admin_ids=admins, is_prime=False)))
            self.assertFalse(run_sync(runtime_config.should_gate_user_with_ads(202, admin_ids=admins, is_prime=True)))
            self.assertTrue(run_sync(runtime_config.should_gate_user_with_ads(202, admin_ids=admins, is_prime=False)))

            # Gate 1 (12h Monetag Verify) and Gate 2 (Per-file OnlineMP4 Adsterra) are independent!
            run_sync(runtime_config.update_runtime_config({
                "ads_admin_only": False,
                "verify_gate_enabled": True,
                "file_gate_enabled": True,
                "verify_pass_hours": 12,
            }))
            # 1) Both ON + no pass -> Gate 1 (verify)
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "verify")
            # 2) Grant verify pass -> Gate 1 satisfied, Gate 2 (OnlineMP4 per-file) STILL active!
            run_sync(runtime_config.grant_verify_pass(202))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "file")
            # 3) Reset verify passes -> Gate 1 triggers again
            run_sync(runtime_config.clear_all_verify_passes())
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "verify")
            # 4) Turn OnlineMP4 File Gate OFF while Verify Gate is ON -> granted pass skips all gates for 12h
            run_sync(runtime_config.update_runtime_config({"file_gate_enabled": False}))
            run_sync(runtime_config.grant_verify_pass(202))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "none")
            # 5) Turn Monetag Verify Gate OFF while OnlineMP4 File Gate ON -> per-file OnlineMP4 only
            run_sync(runtime_config.update_runtime_config({"verify_gate_enabled": False, "file_gate_enabled": True}))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "file")
            # 6) Both OFF -> no gate
            run_sync(runtime_config.update_runtime_config({"verify_gate_enabled": False, "file_gate_enabled": False}))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(202, admin_ids=admins, is_prime=False)), "none")
            # Restore both ON for fresh-user grace test below
            run_sync(runtime_config.update_runtime_config({"verify_gate_enabled": True, "file_gate_enabled": True}))
            run_sync(runtime_config.clear_all_verify_passes())

            # Brand-new user gets 3 free files / 24h without verification or ads; existing users do not
            run_sync(runtime_config.register_new_user_grace(777, is_new_user=True))
            run_sync(runtime_config.register_new_user_grace(888, is_new_user=False))
            self.assertTrue(run_sync(runtime_config.is_fresh_grace_user(777)))
            self.assertFalse(run_sync(runtime_config.is_fresh_grace_user(888)))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(777, admin_ids=admins, is_prime=False)), "none")
            for _ in range(3):
                run_sync(runtime_config.consume_fresh_grace_use(777))
            self.assertFalse(run_sync(runtime_config.is_fresh_grace_user(777)))
            self.assertEqual(run_sync(runtime_config.get_user_gate_requirement(777, admin_ids=admins, is_prime=False)), "verify")

            # Master Ads OFF disables ads everywhere
            run_sync(runtime_config.update_runtime_config({"ads_enabled": False}))
            self.assertFalse(run_sync(runtime_config.should_gate_user_with_ads(202, admin_ids=admins, is_prime=False)))
        runtime_config.reset_runtime_state_for_tests()

    def test_ad_gate_tokens_challenge_and_templates(self):
        import time as _t
        from unittest.mock import patch
        from util import ad_gate, runtime_config
        from util.render_template import inject_ad_slots

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        runtime_config.reset_runtime_state_for_tests()
        ad_gate.reset_ad_gate_state_for_tests()
        with patch.object(runtime_config, "get_runtime_db", return_value=None), \
                patch.dict(os.environ, {"ADMINS": "101"}, clear=False):
            run_sync(runtime_config.update_runtime_config({
                "gate_base_url": "https://onlinemp4.com",
                "ads_enabled": True,
                "ads_admin_only": True,
                "ads_timer_seconds": 8,
                "ad_head_script": "<script>pop()</script>",
                "ad_social_script": "<script>soc()</script>",
                "ad_top_html": "<div>TOP</div>",
            }))

            url = ad_gate.build_gate_url("file", "ABC123FILEID", file_bot_username="iMoviesMagic_Bot", user_id=101)
            self.assertTrue(url.startswith("https://onlinemp4.com/f/"))
            tok_part = url.split("/f/", 1)[1]
            decoded = ad_gate.decode_gate_token(tok_part)
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded["v"], "ABC123FILEID")
            self.assertEqual(decoded["u"], 101)
            self.assertIsNone(ad_gate.decode_gate_token(tok_part + "tamper"))

            # Keyboard integration with file_url_builder
            kb = build_autofilter_keyboard(
                [{"_id": "ABC123FILEID", "file_name": "Movie.720p.mkv", "file_size": 1000000}],
                "iMoviesMagic_Bot",
                file_url_builder=lambda f: ad_gate.build_gate_url("file", f["_id"], user_id=101),
            )
            self.assertEqual(kb.inline_keyboard[0][0].url, url)

            # Render challenge rejects immediate bypass, allows after timer
            challenge = ad_gate.create_render_challenge(tok_part, 8)
            ok_early, _, wait_left = ad_gate.verify_render_challenge(challenge, now_ts=_t.time() + 1)
            self.assertFalse(ok_early)
            self.assertGreater(wait_left, 0)

            ok_ready, gate_data, wait_done = ad_gate.verify_render_challenge(challenge, now_ts=_t.time() + 9)
            self.assertTrue(ok_ready)
            self.assertEqual(wait_done, 0)
            self.assertEqual(gate_data["v"], "ABC123FILEID")

            # Short unlock ID fits comfortably in Telegram's 64-char start payload
            unlock_id = run_sync(ad_gate.mint_unlock_token(gate_data))
            self.assertLessEqual(len(f"go_{unlock_id}"), 24)

            status_bad, _ = run_sync(ad_gate.consume_unlock_token(unlock_id, 999))
            self.assertEqual(status_bad, "mismatch")

            status_ok, tok_doc = run_sync(ad_gate.consume_unlock_token(unlock_id, 101))
            self.assertEqual(status_ok, "ok")
            self.assertEqual(tok_doc["target_id"], "ABC123FILEID")

            # Ad slot injection helper respects include_ads toggle & gate.html / home.html render cleanly
            tpl = "{{AD_HEAD_SCRIPT}}|{{AD_TOP_HTML}}|{{AD_SOCIAL_SCRIPT}}"
            self.assertIn("<script>pop()</script>", inject_ad_slots(tpl, include_ads=True))
            self.assertEqual(inject_ad_slots(tpl, include_ads=False), "||")

            from util.render_template import render_gate_page, render_home_page, render_legal_page
            home_html = run_sync(render_home_page())
            self.assertIn("OnlineMP4", home_html)
            self.assertNotIn("<script>pop()</script>", home_html)  # Admin test mode keeps public homepage clean

            self.assertIn("Privacy Policy", render_legal_page("privacy"))

            gate_html_adm = run_sync(render_gate_page(
                tok_part, gate_data, file_name="Test.Movie.720p.mkv", file_size="1.2 GB", file_bot_username="iMoviesMagic_Bot"
            ))
            self.assertIn("<script>pop()</script>", gate_html_adm)
            self.assertIn("Scroll Down to Get File", gate_html_adm)
            self.assertIn("Tap to Generate File Link", gate_html_adm)
            self.assertIn('<div id="scrollStepBox" style="">', gate_html_adm)
            self.assertLess(gate_html_adm.index('id="scrollStepBox"'), gate_html_adm.index('id="topAdFrame"'))
            self.assertLess(gate_html_adm.index('id="midAdFrame"'), gate_html_adm.index('id="bottomGateSection"'))

            # With 0s quick-gate + ads enabled: Scroll Down & Tap to Generate STAY visible, and 0s challenge unlocks immediately
            run_sync(runtime_config.update_runtime_config({"ads_timer_seconds": 0}))
            gate_html_instant = run_sync(render_gate_page(
                tok_part, gate_data, file_name="Test.Movie.720p.mkv", file_size="1.2 GB", file_bot_username="iMoviesMagic_Bot"
            ))
            self.assertIn("<script>pop()</script>", gate_html_instant)
            self.assertIn('<div id="scrollStepBox" style="">', gate_html_instant)
            self.assertIn('<div id="stepStartBox" style="">', gate_html_instant)
            self.assertIn("Instant unlock", gate_html_instant)
            ch0 = ad_gate.create_render_challenge(tok_part, 0)
            ok0, gd0, rem0 = ad_gate.verify_render_challenge(ch0, now_ts=_t.time())
            self.assertTrue(ok0)
            self.assertEqual(rem0, 0)
            self.assertEqual(gd0["v"], "ABC123FILEID")

            # Step-1 Verification URL (/verify/...) renders dedicated Monetag Mini App page (NO OnlineMP4 / NO Adsterra)
            run_sync(runtime_config.update_runtime_config({
                "ads_enabled": True,
                "monetag_zone_id": "12508981",
                "monetag_sdk_fn": "show_12508981",
            }))
            v_url = ad_gate.build_verify_url("file", "ABC123FILEID", file_bot_username="iMoviesMagic_Bot", user_id=101)
            self.assertTrue(v_url.startswith("https://onlinemp4.com/verify/"))
            v_tok = v_url.split("/verify/", 1)[1]
            v_data = ad_gate.decode_gate_token(v_tok)
            self.assertEqual(v_data.get("m"), "verify")
            v_html = run_sync(render_gate_page(
                v_tok, v_data, file_name="Test.Movie.720p.mkv", file_size="1.2 GB", file_bot_username="iMoviesMagic_Bot", mode="verify"
            ))
            self.assertIn("12 Hours", v_html)
            self.assertIn("Verifying Access...", v_html)
            self.assertIn("runGate()", "".join(v_html.split()))
            self.assertIn("show_12508981", v_html)
            self.assertNotIn("15s", v_html)
            self.assertNotIn("OnlineMP4", v_html)
            self.assertNotIn("<script>pop()</script>", v_html)
            self.assertNotIn("<div>TOP</div>", v_html)

            # Non-admin hitting a gate URL during Admin-Only Test Mode gets instant unlock without ads
            non_adm_url = ad_gate.build_gate_url("file", "ABC123FILEID", file_bot_username="iMoviesMagic_Bot", user_id=202)
            non_adm_data = ad_gate.decode_gate_token(non_adm_url.split("/f/", 1)[1])
            gate_html_user = run_sync(render_gate_page(
                non_adm_url.split("/f/", 1)[1], non_adm_data,
                file_name="Test.Movie.720p.mkv", file_size="1.2 GB", file_bot_username="iMoviesMagic_Bot"
            ))
            self.assertNotIn("<script>pop()</script>", gate_html_user)
            self.assertIn("t.me/iMoviesMagic_Bot?start=go_", gate_html_user)

            # Turn ads OFF globally -> gate renders instant bot unlock with zero ad scripts
            run_sync(runtime_config.update_runtime_config({"ads_enabled": False}))
            gate_html_off = run_sync(render_gate_page(
                tok_part, gate_data, file_name="Test.Movie.720p.mkv", file_size="1.2 GB", file_bot_username="iMoviesMagic_Bot"
            ))
            self.assertNotIn("<script>pop()</script>", gate_html_off)
            self.assertIn("t.me/iMoviesMagic_Bot?start=go_", gate_html_off)

        runtime_config.reset_runtime_state_for_tests()
        ad_gate.reset_ad_gate_state_for_tests()

    def test_dynamic_runtime_force_sub_and_admin_panel(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from util import admin_panel, runtime_config
        from autofilter_bot.config import Config
        from autofilter_bot.bot.force_sub import get_force_sub_targets

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        runtime_config.reset_runtime_state_for_tests()
        cfg = Config(
            api_id=1, api_hash="x", bot_token="123:abc", file_bot_username="filebot",
            database_uri="mongodb://localhost", database_name="db", collection_name="files",
            admin_ids=frozenset({555}), log_channel=None, update_channel=None, public_channel=None,
            library_channels=frozenset(), tmdb_api_key="", updates_channel_link="",
            updates_channel_invite_link="", movie_group_1_url="", movie_group_2_url="",
            auth_channels=(-100111,), auth_channel_invite_urls=("https://t.me/+envlink",),
        )
        env_targets = get_force_sub_targets(cfg)
        self.assertEqual(env_targets[0]["ref"], -100111)
        self.assertEqual(env_targets[0]["url"], "https://t.me/+envlink")

        # Admin panel adds Primary Force-Sub channel dynamically & syncs Secondary
        from utils import get_auth_targets, has_auth_channels
        client = MagicMock()
        client.get_chat = AsyncMock(side_effect=Exception("offline"))
        with patch.object(runtime_config, "get_runtime_db", return_value=None):
            runtime_config.set_pending_admin_input("primary", 555, "fsub_add", {"target_bot": "primary"})
            msg = MagicMock()
            msg.from_user = SimpleNamespace(id=555)
            msg.chat = SimpleNamespace(id=555)
            msg.text = "-100999888777 https://t.me/+LiveInvite"
            msg.reply_text = AsyncMock()
            consumed = run_sync(admin_panel.handle_pending_admin_message(client, msg, bot_role="primary", extra_admins={555}))
            self.assertTrue(consumed)

            live_targets = get_force_sub_targets(cfg)
            self.assertEqual(len(live_targets), 2)
            self.assertEqual(live_targets[1]["ref"], -100999888777)
            self.assertEqual(live_targets[1]["url"], "https://t.me/+LiveInvite")

            # Secondary Force-Sub override via runtime config
            run_sync(runtime_config.update_runtime_config({
                "secondary_auth_channels": [{"target": "-100777666555", "url": "https://t.me/+SecInvite"}]
            }))
            sec_targets = get_auth_targets()
            self.assertTrue(has_auth_channels())
            self.assertEqual(sec_targets[0]["ref"], -100777666555)
            self.assertEqual(sec_targets[0]["url"], "https://t.me/+SecInvite")

            # /admin keeps Ads & Mode Controls (including Popunder toggle) without complex Ad Codes menu
            home_text, home_kb = admin_panel._build_home_view()
            flat_cbs = [btn.callback_data for row in home_kb.inline_keyboard for btn in row]
            self.assertIn("adm:fsub:primary", flat_cbs)
            self.assertIn("adm:ads", flat_cbs)
            self.assertIn("adm:stream", flat_cbs)
            self.assertIn("adm:stats", flat_cbs)
            self.assertNotIn("adm:codes", flat_cbs)

            ads_text, ads_kb = admin_panel._build_ads_view()
            ads_cbs = [btn.callback_data for row in ads_kb.inline_keyboard for btn in row]
            self.assertIn("adm:ads_toggle_master", ads_cbs)
            self.assertIn("adm:ads_toggle_aud", ads_cbs)
            self.assertIn("adm:ads_toggle_pop", ads_cbs)
            self.assertIn("adm:ads_toggle_vgate", ads_cbs)
            self.assertIn("adm:ads_toggle_fgate", ads_cbs)
            self.assertIn("adm:ads_set_monetag", ads_cbs)
            self.assertNotIn("adm:codes", ads_cbs)

            # Toggle Gate 1 (Monetag Verify) and Gate 2 (OnlineMP4 File Gate) independently via /admin
            q_g = MockCallbackQuery()
            q_g.from_user = SimpleNamespace(id=555)
            q_g.answer = AsyncMock()
            q_g.message = MagicMock()
            q_g.message.edit_text = AsyncMock()
            q_g.data = "adm:ads_toggle_vgate"
            run_sync(admin_panel.handle_admin_callback(client, q_g, extra_admins={555}))
            self.assertFalse(runtime_config.is_verify_gate_enabled())
            q_g.data = "adm:ads_toggle_fgate"
            run_sync(admin_panel.handle_admin_callback(client, q_g, extra_admins={555}))
            self.assertFalse(runtime_config.is_file_gate_enabled())
            q_g.data = "adm:ads_toggle_vgate"
            run_sync(admin_panel.handle_admin_callback(client, q_g, extra_admins={555}))
            q_g.data = "adm:ads_toggle_fgate"
            run_sync(admin_panel.handle_admin_callback(client, q_g, extra_admins={555}))
            self.assertTrue(runtime_config.is_verify_gate_enabled())
            self.assertTrue(runtime_config.is_file_gate_enabled())

            # File DM copyright warning has no /premium prompt, verify gate has no Join Premium button,
            # and sent files attach Daily Movie Updates button
            import sys as _sys
            fake_cmd_info = MagicMock(
                ADMINS=[555], LOG_CHANNEL=0, URL="https://go.onlinemp4.com/", BATCH_FILE_CAPTION="",
                MOVIE_GROUP_USERNAME="Movies", PICS=["x.jpg"],
            )
            fake_cmd_utils = MagicMock(
                get_settings=AsyncMock(return_value={}),
                get_size=lambda s: f"{s} B",
                is_subscribed=AsyncMock(return_value=True),
                has_auth_channels=lambda: False,
                save_group_settings=AsyncMock(),
                temp=SimpleNamespace(U_NAME="iMoviesMagic_Bot", B_NAME="Bot", GETALL={}),
                format_file_caption=lambda t, s, c=None, **kw: f"{t} ({s})",
                get_seconds=lambda x: 0,
                get_tutorial=AsyncMock(return_value=""),
                get_shortlink=AsyncMock(return_value=""),
            )
            fake_ia_db = MagicMock(
                Media=MagicMock(),
                get_file_details=AsyncMock(return_value=[SimpleNamespace(file_name="Test.mkv", file_size=1024, caption="")]),
                unpack_new_file_id=lambda fid: (fid, ""),
            )
            fake_uc_db = MagicMock(db=MagicMock())
            with patch.dict(_sys.modules, {
                "Script": MagicMock(script=MagicMock(START_TXT="Hi")),
                "info": fake_cmd_info,
                "utils": fake_cmd_utils,
                "database.ia_filterdb": fake_ia_db,
                "database.users_chats_db": fake_uc_db,
                "database.connections_mdb": MagicMock(active_connection=AsyncMock()),
                "pyrogram.errors.exceptions": MagicMock(),
                "pyrogram.errors.exceptions.bad_request_400": MagicMock(MessageTooLong=Exception),
            }):
                import importlib.util as _ilu
                spec = _ilu.spec_from_file_location("test_cmd_mod", "plugins/commands.py")
                cmd_mod = _ilu.module_from_spec(spec)
                spec.loader.exec_module(cmd_mod)
                upd_kb = cmd_mod._build_file_updates_markup()
                self.assertEqual(upd_kb.inline_keyboard[-1][0].text, "🎬 Daily Movie Updates")
                self.assertEqual(upd_kb.inline_keyboard[-1][0].url, "https://t.me/+1nliFdyUlnc1NmVl")

                vc_client = MagicMock()
                vc_client.send_photo = AsyncMock()
                vc_client.send_message = AsyncMock()
                run_sync(runtime_config.update_runtime_config({"gate_base_url": "https://go.onlinemp4.com"}))
                run_sync(cmd_mod.send_ad_gate_prompt(vc_client, 555, "Adm", "file", "FID1", gate_mode="verify"))
                sent_call = vc_client.send_photo.call_args or vc_client.send_message.call_args
                v_kb = sent_call.kwargs["reply_markup"]
                self.assertEqual(len(v_kb.inline_keyboard), 1)
                self.assertIn("Verify Now", v_kb.inline_keyboard[0][0].text)
                self.assertNotIn("15s", v_kb.inline_keyboard[0][0].text)
                self.assertIsNotNone(v_kb.inline_keyboard[0][0].web_app)
                vc_client.send_cached_media = AsyncMock(return_value=SimpleNamespace(id=777, chat=SimpleNamespace(id=555)))
                with patch.object(cmd_mod.stream_helper, "send_stream_post_for_file", AsyncMock(return_value=None)), \
                        patch.object(cmd_mod.stream_helper, "schedule_background_task", lambda c: (c.close() if hasattr(c, "close") else None)):
                    delivered_ok = run_sync(cmd_mod.deliver_unlocked_token_payload(
                        vc_client, 555, {"target_type": "file", "target_id": "FID1", "protect": False}
                    ))
                    self.assertTrue(delivered_ok)
                    self.assertEqual(vc_client.send_cached_media.call_count, 1)
                    cm_kb = vc_client.send_cached_media.call_args.kwargs["reply_markup"]
                    self.assertEqual(cm_kb.inline_keyboard[-1][0].url, "https://t.me/+1nliFdyUlnc1NmVl")
                    sent_texts = [c.kwargs.get("text", "") for c in vc_client.send_message.call_args_list]
                    self.assertFalse(any("not found in database" in t for t in sent_texts))

                run_sync(runtime_config.update_runtime_config({"gate_base_url": ""}))

                # Default Monetag Zone is pre-configured to 12508981 even before /admin save
                runtime_config.reset_runtime_state_for_tests()
                self.assertEqual(runtime_config.get_monetag_zone_id(), "12508981")
                self.assertEqual(runtime_config.get_monetag_sdk_fn(), "show_12508981")

                # Primary Bot Database exposes is_known_user (never nonexistent db.bot_users)
                from autofilter_bot.core.database import Database
                self.assertTrue(hasattr(Database, "is_known_user"))
                with open("autofilter_bot/bot/admin_commands.py", "r", encoding="utf-8") as af, \
                        open("autofilter_bot/bot/autofilter.py", "r", encoding="utf-8") as pf:
                    self.assertNotIn("db.bot_users", af.read())
                    self.assertNotIn("db.bot_users", pf.read())

            with open("plugins/commands.py", "r", encoding="utf-8") as cf:
                cmd_src = cf.read()
            self.assertNotIn("Tired of ads &amp; auto-delete", cmd_src)
            self.assertNotIn("Skip Ads Forever", cmd_src)

            # Toggle Popunder OFF via /admin callback -> strips ad_head_script while keeping banners
            q_pop = MockCallbackQuery()
            q_pop.from_user = SimpleNamespace(id=555)
            q_pop.answer = AsyncMock()
            q_pop.message = MagicMock()
            q_pop.message.edit_text = AsyncMock()
            q_pop.data = "adm:ads_toggle_pop"
            run_sync(runtime_config.update_runtime_config({
                "ads_enabled": True,
                "popunder_enabled": True,
                "ad_head_script": "<script>pop()</script>",
                "ad_top_html": "<div>TOP</div>",
            }))
            run_sync(admin_panel.handle_admin_callback(client, q_pop, extra_admins={555}))
            self.assertFalse(runtime_config.is_popunder_enabled())
            from util.render_template import inject_ad_slots
            rendered_no_pop = inject_ad_slots("{{AD_HEAD_SCRIPT}}|{{AD_TOP_HTML}}", include_ads=True)
            self.assertEqual(rendered_no_pop, "|<div>TOP</div>")
            self.assertIn("<script>pop()</script>", runtime_config.get_ad_snippets()["ad_head_script"])

            # Gate domain normalization & Monetag SDK script resolution via runtime_config
            run_sync(runtime_config.update_runtime_config({
                "gate_base_url": "go.onlinemp4.com/",
                "monetag_zone_id": "12508981",
                "monetag_sdk_fn": "show_12508981",
            }))
            self.assertEqual(runtime_config.get_gate_base_url(), "https://go.onlinemp4.com")
            self.assertEqual(runtime_config.get_monetag_zone_id(), "12508981")
            self.assertEqual(runtime_config.get_monetag_sdk_fn(), "show_12508981")
            self.assertIn("data-zone='12508981'", runtime_config.get_monetag_sdk_script())

            # Reset back to env defaults
            run_sync(runtime_config.update_runtime_config({"primary_auth_channels": None, "secondary_auth_channels": None}))
            reset_targets = get_force_sub_targets(cfg)
            self.assertEqual(len(reset_targets), 1)
            self.assertEqual(reset_targets[0]["ref"], -100111)
        runtime_config.reset_runtime_state_for_tests()

    def test_miniapp_stream_page_rendering_and_monetag(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from util import ad_gate, runtime_config
        from util.render_template import render_page

        def run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as exc:
                return exc.value
            finally:
                coro.close()

        runtime_config.reset_runtime_state_for_tests()
        fake_info = MagicMock(LOG_CHANNEL=-100999, URL="https://go.onlinemp4.com/")
        fake_lazybot = MagicMock(LazyPrincessBot=MagicMock())
        fake_fprops = MagicMock(
            get_file_ids=AsyncMock(
                return_value=SimpleNamespace(
                    unique_id="abc123xyz",
                    mime_type="video/x-matroska",
                    file_name="Door.Lock.2018.1080p.mkv",
                    file_size=2_147_483_648,
                )
            )
        )
        fake_exc = MagicMock(InvalidHash=Exception)

        with patch.object(runtime_config, "get_runtime_db", return_value=None), \
                patch.dict(sys.modules, {
                    "info": fake_info,
                    "lazybot": fake_lazybot,
                    "util.file_properties": fake_fprops,
                    "server.exceptions": fake_exc,
                }):
            run_sync(runtime_config.update_runtime_config({
                "ads_enabled": True,
                "ads_admin_only": True,
                "web_ads_enabled": True,
                "miniapp_player_enabled": True,
                "monetag_zone_id": "12508981",
                "monetag_sdk_fn": "show_12508981",
                "ad_head_script": "<script>pop()</script>",
                "ad_top_html": "<div>TOP</div>",
            }))
            adp_tok = ad_gate.create_stream_ad_token(42)

            # 1. Mini App mode (?webapp=1 + adp) injects Monetag SDK (5m first / 15m repeat scheduler), Join Premium & DL Page route
            req_wa = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok, "webapp": "1"}),
            )
            html_wa = run_sync(render_page(42, "abc123", request=req_wa))
            self.assertIn("data-zone='12508981'", html_wa)
            self.assertIn('"show_12508981"', html_wa)
            self.assertIn("triggerMonetagInterstitial", html_wa)
            self.assertIn("const playerFirstAdSeconds = Math.max(10, Number(300)", html_wa)
            self.assertIn("const playerRepeatAdSeconds = Math.max(30, Number(900)", html_wa)
            self.assertIn("Join Premium", html_wa)
            self.assertIn("/dl/42/", html_wa)
            self.assertNotIn("miniAppOverlay", html_wa)
            self.assertNotIn("<script>pop()</script>", html_wa)

            # 1b. VIP noad signed token strips Monetag + Adsterra + DL gate page; tampered token does not!
            noad_tok = ad_gate.create_stream_privilege_token(42, "noad")
            req_vip = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok, "noad": noad_tok, "webapp": "1"}),
            )
            html_vip = run_sync(render_page(42, "abc123", request=req_vip))
            self.assertNotIn("data-zone='12508981'", html_vip)
            self.assertNotIn("/dl/42/", html_vip)
            self.assertIn("const isVip = true", html_vip)

            req_tamper = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok, "noad": "fake1234", "webapp": "1"}),
            )
            html_tamper = run_sync(render_page(42, "abc123", request=req_tamper))
            self.assertIn("data-zone='12508981'", html_tamper)
            self.assertIn("const isVip = false", html_tamper)

            # 1c. Fresh grace signed token skips Monetag SDK while non-VIP DL page still renders Adsterra
            grace_tok = ad_gate.create_stream_privilege_token(42, "grace")
            req_grace = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok, "grace": grace_tok, "webapp": "1"}),
            )
            html_grace = run_sync(render_page(42, "abc123", request=req_grace))
            self.assertNotIn("data-zone='12508981'", html_grace)
            self.assertIn("const isGraceUser = true", html_grace)

            from util.render_template import render_dl_page
            dl_html = run_sync(render_dl_page(42, "abc123", request=SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok}),
            )))
            self.assertIn("<div>TOP</div>", dl_html)
            self.assertNotIn("<script>pop()</script>", dl_html)
            self.assertIn("Download File to Device", dl_html)
            self.assertIn("Join Premium", dl_html)
            self.assertNotIn("Safari Playback Limit Reached", html_wa)
            self.assertIn("Safari Cannot Play This File Format", html_wa)
            self.assertIn("copy the stream link below", html_wa)
            self.assertIn("external browser", html_wa)
            self.assertIn("Copy Stream Link", html_wa)
            self.assertIn("openExternalWatch", html_wa)
            self.assertIn("buildSafariFormatNotice", html_wa)
            self.assertIn("dlAdShown", html_wa)
            self.assertIn("browserDlReadyBtn", html_wa)
            self.assertIn("Visit Browser to Download", html_wa)
            self.assertIn("try_instant_view: false", html_wa)
            self.assertIn("toggleSmartFullscreen", html_wa)
            self.assertIn("toggleRotateScreen", html_wa)
            self.assertIn("document.documentElement", html_wa)
            self.assertIn("z-index: 900", html_wa)
            self.assertIn("z-index: 950", html_wa)
            self.assertIn("audioTrackSelect", html_wa)
            self.assertIn("subtitleTrackSelect", html_wa)
            self.assertIn("qualitySelect", html_wa)
            self.assertIn("hudSettingsBtn", html_wa)
            self.assertIn("hudSettingsPanel", html_wa)
            self.assertIn("enableIosHlsMode", html_wa)
            self.assertIn("enableH264CompatFallback", html_wa)
            self.assertIn("handleBlackVideoDetected", html_wa)
            self.assertIn("player-inner-hud", html_wa)
            self.assertNotIn("overflow-x: auto", html_wa)
            self.assertLess(html_wa.index('id="playerWrapperBox"'), html_wa.index('id="playerMediaToolbar"'))
            self.assertLess(html_wa.index('id="playerMediaToolbar"'), html_wa.index('id="player"'))

            # 2. Browser mode (no webapp) injects Adsterra web tags and omits Monetag Mini App SDK
            req_br = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"adp": adp_tok}),
            )
            html_br = run_sync(render_page(42, "abc123", request=req_br))
            self.assertIn("<script>pop()</script>", html_br)
            self.assertNotIn("data-zone='12508981'", html_br)
            self.assertIn("telegram-web-app.js", html_br)

            # 3. Regular user without adp in Admin Test Mode gets zero ads in both modes
            req_usr = SimpleNamespace(
                headers={"Host": "go.onlinemp4.com", "X-Forwarded-Proto": "https"},
                rel_url=SimpleNamespace(query={"webapp": "1"}),
            )
            html_usr = run_sync(render_page(42, "abc123", request=req_usr))
            self.assertNotIn("data-zone='12508981'", html_usr)
            self.assertNotIn("<script>pop()</script>", html_usr)

            # 4. Master Ads OFF removes BOTH Adsterra AND Monetag SDK even with adp preview token
            run_sync(runtime_config.update_runtime_config({"ads_enabled": False, "ads_admin_only": False}))
            html_master_off_wa = run_sync(render_page(42, "abc123", request=req_wa))
            html_master_off_br = run_sync(render_page(42, "abc123", request=req_br))
            self.assertNotIn("data-zone='12508981'", html_master_off_wa)
            self.assertNotIn("<script>pop()</script>", html_master_off_wa)
            self.assertNotIn("<script>pop()</script>", html_master_off_br)
            self.assertNotIn("<div>TOP</div>", html_master_off_br)
        runtime_config.reset_runtime_state_for_tests()

    def test_stream_player_modes_admin_and_6h_stream_post(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from util import admin_panel, runtime_config, stream_helper

        runtime_config.reset_runtime_state_for_tests()

        async def _exercise():
            with patch.object(runtime_config, "get_runtime_db", return_value=None):
                client = MagicMock()
                query = MockCallbackQuery()
                query.from_user = SimpleNamespace(id=555)
                query.answer = AsyncMock()
                query.message = MagicMock()
                query.message.edit_text = AsyncMock()

                # Open /admin Stream Mode picker and toggle webapp -> external -> both
                query.data = "adm:stream"
                await admin_panel.handle_admin_callback(client, query, extra_admins={555})
                self.assertIn("Stream Player Display Mode", query.message.edit_text.call_args.args[0])

                query.data = "adm:stream_set:webapp"
                await admin_panel.handle_admin_callback(client, query, extra_admins={555})
                self.assertEqual(runtime_config.get_stream_player_mode(), "webapp")
                self.assertTrue(runtime_config.is_miniapp_player_enabled())

                query.data = "adm:stream_set:external"
                await admin_panel.handle_admin_callback(client, query, extra_admins={555})
                self.assertEqual(runtime_config.get_stream_player_mode(), "external")
                self.assertFalse(runtime_config.is_miniapp_player_enabled())

                query.data = "adm:stream_set:both"
                await admin_panel.handle_admin_callback(client, query, extra_admins={555})
                self.assertEqual(runtime_config.get_stream_player_mode(), "both")

                # Verify markup builder obeys all 3 modes
                b_url = "https://go.onlinemp4.com/watch/10/Test.mkv?hash=abc123"
                m_url = f"{b_url}&webapp=1"

                mk_web = stream_helper.build_stream_post_markup(b_url, m_url, mode="webapp", allow_webapp=True)
                self.assertEqual(len(mk_web.inline_keyboard), 1)
                self.assertEqual(mk_web.inline_keyboard[0][0].web_app.url, m_url)

                mk_ext = stream_helper.build_stream_post_markup(b_url, m_url, mode="external", allow_webapp=True)
                self.assertEqual(len(mk_ext.inline_keyboard), 1)
                self.assertIsNone(mk_ext.inline_keyboard[0][0].web_app)
                self.assertEqual(mk_ext.inline_keyboard[0][0].url, b_url)

                mk_both = stream_helper.build_stream_post_markup(b_url, m_url, mode="both", allow_webapp=True)
                self.assertEqual(mk_both.inline_keyboard[0][0].web_app.url, m_url)
                self.assertEqual(mk_both.inline_keyboard[1][0].url, b_url)

                mk_grp = stream_helper.build_stream_post_markup(b_url, m_url, mode="webapp", allow_webapp=False)
                self.assertIsNone(mk_grp.inline_keyboard[0][0].web_app)
                self.assertEqual(mk_grp.inline_keyboard[0][0].url, b_url)

                # Verify 6-hour auto-delete scheduling for single & Send All stream posts
                await runtime_config.update_runtime_config({
                    "gate_base_url": "https://go.onlinemp4.com",
                    "stream_player_mode": "webapp",
                    "ads_enabled": True,
                    "ads_admin_only": True,
                })
                fake_doc = SimpleNamespace(file_unique_id="abc123xyz", file_name="Test.Movie.mkv", file_size=1234567)
                fake_log_msg = SimpleNamespace(id=777, document=fake_doc)
                bot_client = MagicMock()
                bot_client.send_cached_media = AsyncMock(return_value=fake_log_msg)
                sent_stream_msg = MagicMock()
                sent_stream_msg.delete = AsyncMock()
                bot_client.send_message = AsyncMock(return_value=sent_stream_msg)

                scheduled_delays = []
                with patch.object(
                    stream_helper,
                    "schedule_message_auto_delete",
                    side_effect=lambda msg, delay_seconds=0: scheduled_delays.append((msg, delay_seconds)),
                ):
                    out_msg = await stream_helper.send_stream_post_for_file(
                        bot_client,
                        555,
                        "FILE_ID_1",
                        requester_user_id=555,
                        file_name="Test.Movie.mkv",
                        file_size=1234567,
                        reply_to_message_id=987,
                        log_channel=-1001234567,
                        base_url="https://go.onlinemp4.com/",
                        bot_username="iMoviesMagic_Bot",
                        admin_ids={555},
                    )
                    self.assertIs(out_msg, sent_stream_msg)
                    self.assertEqual(len(scheduled_delays), 1)
                    self.assertEqual(scheduled_delays[0][1], 21600)
                    msg_text = bot_client.send_message.call_args.kwargs["text"]
                    msg_kb = bot_client.send_message.call_args.kwargs["reply_markup"]
                    self.assertEqual(bot_client.send_message.call_args.kwargs["reply_to_message_id"], 987)
                    self.assertIn("6 hours", msg_text)
                    self.assertIn("Explore 👉 /premium Membership", msg_text)
                    self.assertIn("&adp=", msg_kb.inline_keyboard[0][0].web_app.url)
                    self.assertTrue(msg_kb.inline_keyboard[0][0].web_app.url.endswith("&webapp=1"))

                    # Multi-file consolidation (Send All -> 1 Stream Post, 6h delete)
                    scheduled_delays.clear()
                    bot_client.send_message.reset_mock()
                    multi_msgs = await stream_helper.send_stream_post_for_files(
                        bot_client,
                        202,
                        [
                            {"file_id": "F1", "file_name": "Movie.480p.mkv", "file_size": 500000},
                            {"file_id": "F2", "file_name": "Movie.720p.mkv", "file_size": 900000},
                        ],
                        requester_user_id=202,
                        log_channel=-1001234567,
                        base_url="https://go.onlinemp4.com/",
                        bot_username="iMoviesMagic_Bot",
                        admin_ids={555},
                    )
                    self.assertEqual(len(multi_msgs), 1)
                    self.assertEqual(scheduled_delays[0][1], 21600)
                    bulk_kb = bot_client.send_message.call_args.kwargs["reply_markup"]
                    self.assertEqual(len(bulk_kb.inline_keyboard), 2)
                    self.assertNotIn("&adp=", bulk_kb.inline_keyboard[0][0].web_app.url)

        asyncio.run(_exercise())
        runtime_config.reset_runtime_state_for_tests()

    def test_route_hls_and_transcode_handlers(self):
        import asyncio
        import sys
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from aiohttp.test_utils import make_mocked_request

        # Provide minimal lightweight stubs for bot/DB modules imported by plugins.route
        fake_lazybot = MagicMock(
            multi_clients={0: MagicMock()},
            work_loads={0: 0},
            LazyPrincessBot=MagicMock(username="iMoviesMagic_Bot"),
        )
        fake_exc = MagicMock(FIleNotFound=type("FIleNotFound", (Exception,), {"message": "Not Found"}), InvalidHash=type("InvalidHash", (Exception,), {"message": "Invalid Hash"}))
        fake_custom_dl = MagicMock(ByteStreamer=MagicMock())
        fake_zzint = MagicMock(StartTime=0.0, __version__="1.0")
        fake_info = MagicMock(LOG_CHANNEL=-100123, URL="https://go.onlinemp4.com/", AUTH_CHANNEL=0)
        fake_utils = MagicMock(get_readable_time=lambda s: "0s", temp=SimpleNamespace(U_NAME="iMoviesMagic_Bot"))
        fake_stream_helper = MagicMock()

        with patch.dict(sys.modules, {
            "lazybot": fake_lazybot,
            "server.exceptions": fake_exc,
            "util.custom_dl": fake_custom_dl,
            "zzint": fake_zzint,
            "info": fake_info,
            "utils": fake_utils,
            "util.stream_helper": fake_stream_helper,
        }):
            sys.modules.pop("plugins.route", None)
            from plugins import route as route_mod

            route_mod._PROBE_CACHE.clear()
            route_mod._PROBE_CACHE[9967] = {
                "duration": 35.0,
                "video_codec": "hevc",
                "audio_codecs": ["eac3"],
                "needs_aac": True,
                "audio_tracks": [],
                "subtitle_tracks": [],
                "qualities": [],
            }
            fake_file_id = SimpleNamespace(file_name="Movie.2026.HEVC.mkv", file_size=1024)

            async def _exercise():
                with patch.object(route_mod, "_get_verified_streamer", AsyncMock(return_value=(0, MagicMock(), fake_file_id))), \
                        patch.object(route_mod, "get_ffmpeg_exe", return_value="/usr/bin/ffmpeg"):
                    req_pl = make_mocked_request(
                        "GET",
                        "/hls/AgAD3y9967/index.m3u8?a=1&v=h264&h=480",
                        match_info={"token": "AgAD3y9967"},
                    )
                    resp_pl = await route_mod.hls_playlist_handler(req_pl)
                    self.assertEqual(resp_pl.status, 200)
                    self.assertEqual(resp_pl.content_type, "application/vnd.apple.mpegurl")
                    self.assertIn("/hls/AgAD3y9967/seg/0.ts?a=1&v=h264&h=480", resp_pl.text)
                    self.assertIn("/hls/AgAD3y9967/seg/3.ts?a=1&v=h264&h=480", resp_pl.text)
                    self.assertIn("#EXT-X-ENDLIST", resp_pl.text)

                    req_seg_head = make_mocked_request(
                        "HEAD",
                        "/hls/AgAD3y9967/seg/0.ts",
                        match_info={"token": "AgAD3y9967", "seg_idx": "0"},
                    )
                    resp_seg_head = await route_mod.hls_segment_handler(req_seg_head)
                    self.assertEqual(resp_seg_head.status, 200)
                    self.assertEqual(resp_seg_head.headers["Content-Type"], "video/mp2t")

                    req_tc_head = make_mocked_request(
                        "HEAD",
                        "/transcode/AgAD3y9967?v=h264&h=480",
                        match_info={"path": "AgAD3y9967"},
                    )
                    resp_tc_head = await route_mod.transcode_handler(req_tc_head)
                    self.assertEqual(resp_tc_head.status, 200)
                    self.assertEqual(resp_tc_head.headers["Content-Type"], "video/mp4")

            asyncio.run(_exercise())
            route_mod._PROBE_CACHE.clear()

    def test_premium_plans_admin_payments_and_fsub_bypass(self):
        import asyncio
        import datetime as _dt
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from autofilter_bot.config import Config
        from autofilter_bot.bot.force_sub import get_missing_force_sub
        from util import ad_gate, admin_panel, premium_service, runtime_config

        runtime_config.reset_runtime_state_for_tests()
        premium_service._MEM_PAYMENTS.clear()

        async def _exercise():
            with patch.object(runtime_config, "get_runtime_db", return_value=None):
                # Default plans anchored at Rs. 30 / month
                plans = runtime_config.get_premium_plans()
                self.assertEqual(plans[0]["price_inr"], 30)
                self.assertEqual(plans[0]["days"], 30)

                # Admin toggles gateway, updates player first ad delay -> 5m (300s), toggles plan OFF
                q = MockCallbackQuery()
                q.from_user = SimpleNamespace(id=555, username="adm")
                q.answer = AsyncMock()
                q.message = MagicMock()
                q.message.edit_text = AsyncMock()

                q.data = "adm:tm_set_first:300"
                await admin_panel.handle_admin_callback(MagicMock(), q, extra_admins={555})
                self.assertEqual(runtime_config.get_player_first_ad_seconds(), 300)

                q.data = "adm:plan_tog:0"
                await admin_panel.handle_admin_callback(MagicMock(), q, extra_admins={555})
                self.assertFalse(runtime_config.get_premium_plans()[0]["enabled"])
                self.assertEqual(len(runtime_config.get_premium_plans(enabled_only=True)), 3)

                q.data = "adm:gw_tog:paypal"
                await admin_panel.handle_admin_callback(MagicMock(), q, extra_admins={555})
                self.assertFalse(runtime_config.get_pay_methods()["paypal"])

                # Atomic payment claim + VIP grant extends naive expiry safely
                await premium_service._create_payment_record(
                    pay_ref="ref_vip_1", user_id=999, plan_id="1m", plan_label="1 Month VIP",
                    days=30, amount=30, currency="INR", gateway="razorpay_qr", bot_role="primary",
                )
                first_claim = await premium_service.claim_payment_session(pay_ref="ref_vip_1", payment_id="pay_123", gateway="razorpay_qr")
                second_claim = await premium_service.claim_payment_session(pay_ref="ref_vip_1", payment_id="pay_123", gateway="razorpay_qr")
                self.assertTrue(first_claim)
                self.assertFalse(second_claim)

                exp = await premium_service.grant_vip_days(999, 30, plan_label="1 Month VIP", pay_ref="ref_vip_1")
                self.assertIsNone(exp.tzinfo)
                self.assertGreater(exp, _dt.datetime.now() + _dt.timedelta(days=28))

                # Primary Bot Force-Sub skips when VIP user has fsub_bypass_premium=True
                cfg = Config(
                    api_id=1, api_hash="x", bot_token="123:abc", file_bot_username="filebot",
                    database_uri="mongodb://localhost", database_name="db", collection_name="files",
                    admin_ids=frozenset({555}), log_channel=None, update_channel=None, public_channel=None,
                    library_channels=frozenset(), tmdb_api_key="", updates_channel_link="",
                    updates_channel_invite_link="", movie_group_1_url="", movie_group_2_url="",
                    auth_channels=(-100111,), auth_channel_invite_urls=("https://t.me/+envlink",),
                )
                with patch.object(ad_gate, "check_user_prime_safe", AsyncMock(return_value=True)):
                    missing_vip = await get_missing_force_sub(MagicMock(), 999, cfg)
                    self.assertEqual(missing_vip, [])

                prem_cap = premium_service._build_premium_home_caption("Tester", 999, None)
                self.assertIn("100% Zero Ads", prem_cap)
                self.assertNotIn("adsterra", prem_cap.lower())
                self.assertNotIn("monetag", prem_cap.lower())

                with patch.object(premium_service, "LabeledPrice", None):
                    self.assertFalse(premium_service.is_gateway_configured("stars"))

                # Razorpay QR & PayPal checkout detection, PayPal verification & cancel flow
                with patch.dict(os.environ, {
                    "RAZORPAY_KEY_ID": "rzp_test_123",
                    "RAZORPAY_KEY_SECRET": "sec_123",
                    "PAYPAL_CLIENT_ID": "pp_id_123",
                    "PAYPAL_CLIENT_SECRET": "pp_sec_123",
                }):
                    q_pp = MockCallbackQuery()
                    q_pp.from_user = SimpleNamespace(id=555, username="adm")
                    q_pp.answer = AsyncMock()
                    q_pp.message = MagicMock()
                    q_pp.message.edit_text = AsyncMock()
                    q_pp.data = "adm:gw_tog:paypal"
                    await admin_panel.handle_admin_callback(MagicMock(), q_pp, extra_admins={555})
                    self.assertTrue(runtime_config.get_pay_methods()["paypal"])
                    self.assertTrue(premium_service.is_gateway_configured("razorpay_qr"))
                    self.assertTrue(premium_service.is_gateway_configured("paypal"))
                    gw_kb = premium_service._build_gateway_kb(plans[1])
                    gw_btns = [btn.callback_data for row in gw_kb.inline_keyboard for btn in row if btn.callback_data]
                    self.assertTrue(any(c.startswith("prem:pay:razorpay_qr:") for c in gw_btns))
                    self.assertTrue(any(c.startswith("prem:pay:paypal:") for c in gw_btns))

                await premium_service._create_payment_record(
                    pay_ref="ref_pp_1", user_id=777, plan_id="1m", plan_label="1 Month VIP",
                    days=30, amount=0.50, currency="USD", gateway="paypal", bot_role="primary",
                    order_id="PP_ORD_1", metadata={"paypal_order_id": "PP_ORD_1", "expires_at": 9999999999.0},
                )
                with patch.object(premium_service, "_paypal_get_or_capture", AsyncMock(return_value=(True, "CAP_1"))):
                    res_pp = await premium_service._verify_and_fulfill_paypal(None, "ref_pp_1")
                    self.assertEqual(res_pp, "paid")
                    res_pp_2 = await premium_service._verify_and_fulfill_paypal(None, "ref_pp_1")
                    self.assertEqual(res_pp_2, "already_paid")

                await premium_service._create_payment_record(
                    pay_ref="ref_can_1", user_id=888, plan_id="1m", plan_label="1 Month VIP",
                    days=30, amount=30, currency="INR", gateway="razorpay_qr", bot_role="secondary",
                    order_id="qr_1", metadata={"qr_code_id": "qr_1", "expires_at": 9999999999.0},
                )
                q_can = MockCallbackQuery()
                q_can.from_user = SimpleNamespace(id=888, username="u")
                q_can.answer = AsyncMock()
                q_can.message = MagicMock()
                q_can.message.delete = AsyncMock()
                q_can.data = "prem:cancel:ref_can_1"
                await premium_service.handle_premium_callback(MagicMock(), q_can, bot_role="secondary")
                self.assertEqual((await premium_service.get_payment_by_ref("ref_can_1"))["status"], "cancelled")
                self.assertEqual(await premium_service._verify_and_fulfill_razorpay(None, "ref_can_1"), "cancelled")

        asyncio.run(_exercise())
        premium_service._MEM_PAYMENTS.clear()
        runtime_config.reset_runtime_state_for_tests()


if __name__ == "__main__":
    unittest.main()
