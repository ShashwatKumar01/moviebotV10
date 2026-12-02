# Credit @LazyDeveloper.
# Please Don't remove credit.
# Born to make history @LazyDeveloper !
# Thank you LazyDeveloper for helping us in this Journey
# 🥰  Thank you for giving me credit @LazyDeveloperr  🥰
# for any error please contact me -> telegram@LazyDeveloperr or insta @LazyDeveloperr 
# rip paid developers 🤣 - >> No need to buy paid source code while @LazyDeveloperr is here 😍😍
import asyncio
import inspect
import logging
from typing import AsyncGenerator, Dict, Optional, Union

from info import LOG_CHANNEL
from lazybot import work_loads
from pyrogram import Client, raw, utils
from pyrogram.errors import (
    AuthBytesInvalid,
    AuthKeyUnregistered,
    FileMigrate,
    FileReferenceExpired,
    FloodWait,
    RPCError,
    SessionExpired,
    SessionRevoked,
)
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from pyrogram.session import Auth, Session
from server.exceptions import FIleNotFound

from .file_properties import get_file_ids

logger = logging.getLogger(__name__)


def _is_session_alive(session: Optional[Session]) -> bool:
    """Return True if a Pyrogram Session appears connected and usable."""
    if session is None:
        return False
    conn = getattr(session, "connection", None)
    if conn is None:
        return False
    is_started = getattr(session, "is_started", None)
    if isinstance(is_started, asyncio.Event) and not is_started.is_set():
        return False
    return True


async def _drop_media_session(client: Client, dc_id: int) -> None:
    """Safely close and remove a stale media session from client.media_sessions."""
    session = client.media_sessions.pop(dc_id, None)
    if session is not None:
        try:
            await session.stop()
        except Exception:
            pass


async def _create_pyrogram_session(
    client: Client, dc_id: int, auth_key: bytes, test_mode: bool, is_media: bool = True
) -> Session:
    """Instantiate Session across Pyrogram 2.0.x and 2.2.x constructor signatures."""
    params = inspect.signature(Session.__init__).parameters
    if "server_address" in params and hasattr(client, "get_dc_option"):
        dc_option = await client.get_dc_option(
            dc_id, is_media=is_media, ipv6=getattr(client, "ipv6", False)
        )
        return Session(
            client,
            dc_id,
            dc_option.ip_address,
            dc_option.port,
            auth_key,
            test_mode,
            is_media=is_media,
        )
    return Session(
        client,
        dc_id,
        auth_key,
        test_mode,
        is_media=is_media,
    )


async def _create_auth_key(client: Client, dc_id: int, test_mode: bool) -> bytes:
    """Create a DC auth key across Pyrogram 2.0.x and 2.2.x Auth signatures."""
    params = inspect.signature(Auth.__init__).parameters
    if "server_address" in params and hasattr(client, "get_dc_option"):
        dc_option = await client.get_dc_option(
            dc_id, is_media=False, ipv6=getattr(client, "ipv6", False)
        )
        return await Auth(
            client, dc_id, dc_option.ip_address, dc_option.port, test_mode
        ).create()
    return await Auth(client, dc_id, test_mode).create()


async def _session_request(media_session: Session, query: raw.core.TLObject):
    """Execute a raw TL query on a Session using invoke() when available, else send()."""
    if hasattr(media_session, "invoke"):
        return await media_session.invoke(query, retries=3, timeout=20, sleep_threshold=15)
    return await media_session.send(query, timeout=20)


class ByteStreamer:
    def __init__(self, client: Client):
        """A custom class that holds the cache of a specific client and class functions.
        attributes:
            client: the client that the cache is for.
            cached_file_ids: a dict of cached file IDs.
            cached_file_properties: a dict of cached file properties.

        functions:
            generate_file_properties: returns the properties for a media of a specific message contained in Tuple.
            generate_media_session: returns the media session for the DC that contains the media file.
            yield_file: yield a file from telegram servers for streaming.
        """
        self.clean_timer = 30 * 60
        self.client: Client = client
        self.cached_file_ids: Dict[int, FileId] = {}
        self._session_locks: Dict[int, asyncio.Lock] = {}
        try:
            asyncio.create_task(self.clean_cache())
        except RuntimeError:
            pass

    def _get_dc_lock(self, dc_id: int) -> asyncio.Lock:
        lock = self._session_locks.get(dc_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[dc_id] = lock
        return lock

    async def get_file_properties(self, id: int, force_refresh: bool = False) -> FileId:
        """Returns the properties of a media of a specific message as a FileId."""
        if force_refresh or id not in self.cached_file_ids:
            await self.generate_file_properties(id)
            logger.debug("Cached file properties for message with ID %s", id)
        return self.cached_file_ids[id]

    async def generate_file_properties(self, id: int) -> FileId:
        """Generates and caches FileId properties for a message in LOG_CHANNEL."""
        file_id = await get_file_ids(self.client, LOG_CHANNEL, id)
        if not file_id:
            logger.debug("Message with ID %s not found", id)
            raise FIleNotFound
        self.cached_file_ids[id] = file_id
        return file_id

    async def generate_media_session(
        self, client: Client, dc_id_or_file: Union[FileId, int], force_recreate: bool = False
    ) -> Session:
        """Return an active media session for the target DC, recreating it if stale."""
        dc_id = dc_id_or_file.dc_id if isinstance(dc_id_or_file, FileId) else int(dc_id_or_file)

        async with self._get_dc_lock(dc_id):
            if force_recreate:
                await _drop_media_session(client, dc_id)

            media_session = client.media_sessions.get(dc_id)
            if media_session is not None and _is_session_alive(media_session):
                return media_session

            if media_session is not None:
                logger.info("Media session for DC %s was disconnected; recreating...", dc_id)
                await _drop_media_session(client, dc_id)

            if hasattr(client, "get_session"):
                try:
                    media_session = await client.get_session(dc_id, is_media=True)
                    if _is_session_alive(media_session):
                        return media_session
                    await _drop_media_session(client, dc_id)
                except Exception as exc:
                    logger.warning("client.get_session(%s) failed (%s); falling back", dc_id, exc)

            test_mode = await client.storage.test_mode()
            storage_dc = await client.storage.dc_id()
            if dc_id != storage_dc:
                auth_key = await _create_auth_key(client, dc_id, test_mode)
                media_session = await _create_pyrogram_session(
                    client, dc_id, auth_key, test_mode, is_media=True
                )
                await media_session.start()

                for _ in range(6):
                    exported_auth = await client.invoke(
                        raw.functions.auth.ExportAuthorization(dc_id=dc_id)
                    )
                    try:
                        await _session_request(
                            media_session,
                            raw.functions.auth.ImportAuthorization(
                                id=exported_auth.id, bytes=exported_auth.bytes
                            ),
                        )
                        break
                    except AuthBytesInvalid:
                        logger.debug("Invalid authorization bytes for DC %s; retrying", dc_id)
                        continue
                else:
                    await media_session.stop()
                    raise AuthBytesInvalid
            else:
                auth_key = await client.storage.auth_key()
                media_session = await _create_pyrogram_session(
                    client, dc_id, auth_key, test_mode, is_media=True
                )
                await media_session.start()

            logger.info("Created media session for DC %s", dc_id)
            client.media_sessions[dc_id] = media_session
            return media_session

    @staticmethod
    async def get_location(
        file_id: FileId,
    ) -> Union[
        raw.types.InputPhotoFileLocation,
        raw.types.InputDocumentFileLocation,
        raw.types.InputPeerPhotoFileLocation,
    ]:
        """Returns the raw TL file location for the media file."""
        file_type = file_id.file_type

        if file_type == FileType.CHAT_PHOTO:
            if file_id.chat_id > 0:
                peer = raw.types.InputPeerUser(
                    user_id=file_id.chat_id, access_hash=file_id.chat_access_hash
                )
            else:
                if file_id.chat_access_hash == 0:
                    peer = raw.types.InputPeerChat(chat_id=-file_id.chat_id)
                else:
                    peer = raw.types.InputPeerChannel(
                        channel_id=utils.get_channel_id(file_id.chat_id),
                        access_hash=file_id.chat_access_hash,
                    )

            return raw.types.InputPeerPhotoFileLocation(
                peer=peer,
                volume_id=file_id.volume_id,
                local_id=file_id.local_id,
                big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG,
            )
        if file_type == FileType.PHOTO:
            return raw.types.InputPhotoFileLocation(
                id=file_id.media_id,
                access_hash=file_id.access_hash,
                file_reference=file_id.file_reference,
                thumb_size=file_id.thumbnail_size,
            )
        return raw.types.InputDocumentFileLocation(
            id=file_id.media_id,
            access_hash=file_id.access_hash,
            file_reference=file_id.file_reference,
            thumb_size=file_id.thumbnail_size,
        )

    async def yield_file(
        self,
        file_id: FileId,
        index: int,
        offset: int,
        first_part_cut: int,
        last_part_cut: int,
        part_count: int,
        chunk_size: int,
        msg_id: Optional[int] = None,
    ) -> AsyncGenerator[bytes, None]:
        """Custom generator that yields the bytes of the media file."""
        if part_count <= 0:
            return

        client = self.client
        work_loads[index] += 1
        current_part = 1
        active_dc = file_id.dc_id
        location = await self.get_location(file_id)

        try:
            media_session = await self.generate_media_session(client, active_dc)

            while current_part <= part_count:
                r = None
                last_exc = None
                for attempt in range(3):
                    try:
                        r = await _session_request(
                            media_session,
                            raw.functions.upload.GetFile(
                                location=location, offset=offset, limit=chunk_size
                            ),
                        )
                        break
                    except FileMigrate as exc:
                        active_dc = exc.value
                        logger.info("File migrated to DC %s; switching session", active_dc)
                        media_session = await self.generate_media_session(client, active_dc)
                        last_exc = exc
                    except FileReferenceExpired as exc:
                        if msg_id is None:
                            raise
                        logger.info("File reference expired for msg %s; refreshing", msg_id)
                        file_id = await self.get_file_properties(msg_id, force_refresh=True)
                        location = await self.get_location(file_id)
                        active_dc = file_id.dc_id
                        media_session = await self.generate_media_session(client, active_dc)
                        last_exc = exc
                    except FloodWait as exc:
                        wait_s = min(int(getattr(exc, "value", 5) or 5), 30)
                        logger.warning("FloodWait of %ss while streaming msg %s", wait_s, msg_id)
                        await asyncio.sleep(wait_s)
                        last_exc = exc
                    except (
                        AuthKeyUnregistered,
                        AuthBytesInvalid,
                        SessionExpired,
                        SessionRevoked,
                        AttributeError,
                        ConnectionError,
                        OSError,
                        TimeoutError,
                        asyncio.TimeoutError,
                    ) as exc:
                        logger.warning(
                            "Media session error on DC %s (attempt %s/3): %s",
                            active_dc,
                            attempt + 1,
                            exc,
                        )
                        media_session = await self.generate_media_session(
                            client, active_dc, force_recreate=True
                        )
                        last_exc = exc

                if r is None:
                    raise last_exc or RuntimeError("Failed to fetch chunk from Telegram")

                if isinstance(r, raw.types.upload.FileCdnRedirect):
                    # Delegate CDN-redirected chunks (with AES decryption) to Pyrogram
                    start_chunk = offset // chunk_size
                    remaining_chunks = part_count - current_part + 1
                    async for chunk in client.get_file(
                        file_id, limit=remaining_chunks, offset=start_chunk
                    ):
                        if not chunk:
                            break
                        if part_count == 1:
                            yield chunk[first_part_cut:last_part_cut]
                        elif current_part == 1:
                            yield chunk[first_part_cut:]
                        elif current_part == part_count:
                            yield chunk[:last_part_cut]
                        else:
                            yield chunk
                        current_part += 1
                        if current_part > part_count:
                            break
                    break

                if not isinstance(r, raw.types.upload.File):
                    break

                chunk = r.bytes
                if not chunk:
                    break
                if part_count == 1:
                    yield chunk[first_part_cut:last_part_cut]
                elif current_part == 1:
                    yield chunk[first_part_cut:]
                elif current_part == part_count:
                    yield chunk[:last_part_cut]
                else:
                    yield chunk

                current_part += 1
                offset += chunk_size
        except RPCError as exc:
            logger.warning("Telegram RPCError while streaming msg %s: %s", msg_id, exc)
            raise
        finally:
            logger.debug("Finished yielding %s part(s) for msg %s", current_part - 1, msg_id)
            work_loads[index] = max(0, work_loads.get(index, 1) - 1)

    async def clean_cache(self) -> None:
        """Periodically clear cached FileIds to prevent stale file references."""
        while True:
            await asyncio.sleep(self.clean_timer)
            self.cached_file_ids.clear()
            logger.debug("Cleaned the cache")
