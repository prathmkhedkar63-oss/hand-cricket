import hashlib
import json
import os
import shutil
import tempfile
import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from config.settings import settings
from database.file_locker import locker
from database.backup import BackupManager
from database.validators import DataValidator, ValidationError

try:
    import orjson as _orjson
except ImportError:
    _orjson = None

logger = logging.getLogger("json_manager")

class JSONDatabaseManager:
    """
    Robust JSON Database Manager:
    - Dedicated /data directory
    - Atomic writes using temp files and atomic rename
    - Async & thread locking to prevent concurrent write conflicts
    - Automatic creation of 15 required JSON files
    - Backup and automatic recovery from corrupted JSON files
    """

    DEFAULT_SCHEMAS: Dict[str, Any] = {
        "users": {},           # user_id -> user dict
        "statistics": {},      # user_id -> stats dict
        "tournaments": {},     # tournament_id -> tournament dict
        "participants": [],    # list of participant dicts
        "teams": {},           # tournament_id -> {"Team A": [...], "Team B": [...]}
        "active_matches": {},  # live match_id -> match dict (split from historical matches)
        "matches": {},         # match_id -> match dict
        "innings": {},         # innings_id -> innings dict
        "ball_history": [],    # list of ball event dicts
        "hosts": {},           # user_id -> host metadata
        "admins": {},          # user_id -> admin metadata
        "leaderboard": {
            "global_wins": [],
            "highest_runs": [],
            "highest_score": [],
            "best_win_percentage": [],
            "longest_streak": [],
            "weekly": [],
            "monthly": []
        },
        "notifications": [],   # list of notification dicts
        "reports": [],         # list of report / dispute dicts
        "audit_logs": [],      # list of audit records
        "settings": {
            "innings_limit": settings.DEFAULT_INNINGS_LIMIT,
            "wickets_limit": settings.DEFAULT_WICKETS_LIMIT,
            "max_balls": settings.DEFAULT_MAX_BALLS,
            "solo_countdown_seconds": settings.SOLO_TOURNAMENT_COUNTDOWN_SECONDS,
            "turn_timeout_seconds": 60,
            "matchmaking_enabled": True,
            "dispute_auto_pause": True,
            "bot_enabled": True,
            "maintenance_mode": False,
            "solo_mode_enabled": True,
            "host_mode_enabled": True,
            "bot_1v1_enabled": True,
            "antispam_enabled": True,
            "rate_limit_seconds": 0.4,
            "dm_digit_limit_seconds": 0.25,
            "dm_digit_flood_count": 12,
            "heavy_cmd_cooldown": 2.0,
            "media_images_enabled": True,
            "media_videos_enabled": True,
            "backup_interval_minutes": settings.BACKUP_INTERVAL_MINUTES,
            "max_backup_copies": settings.MAX_BACKUP_COPIES,
            "ram_soft_watermark_mb": 250.0,
        }
    }

    LOG_CAP_TABLES: Dict[str, int] = {
        "ball_history": 1000,
        "notifications": 100,
        "audit_logs": 300
    }
    COLD_TABLES = {
        "audit_logs",
        "ball_history",
        "notifications",
        "reports",
        "leaderboard",
        "hosts",
        "admins",
        "participants",
        "teams",
    }

    def _set_cache(self, table: str, data: Any) -> Any:
        self._cache[table] = data
        self._cache_access[table] = time.monotonic()
        return data

    def _evict_tables(self, tables, clear_digest: bool = False) -> int:
        removed = 0
        for tbl in list(tables):
            if tbl in self._cache:
                self._cache.pop(tbl, None)
                self._cache_access.pop(tbl, None)
                if clear_digest:
                    self._last_written_digest.pop(tbl, None)
                self._table_versions[tbl] = self._table_versions.get(tbl, 0) + 1
                removed += 1
        return removed

    def evict_table(self, table: str) -> bool:
        """Immediately evict a single table from in-memory cache."""
        return self._evict_tables((table,)) > 0

    def table_version(self, table: str) -> int:
        """Returns monotonic mutation/eviction version for a table (0 if unchanged)."""
        return self._table_versions.get(table, 0)

    async def load_all_matches(self) -> Dict[str, Any]:
        """Return currently live `"active_matches"` (completed match history is not stored)."""
        active = await self.load("active_matches")
        return dict(active) if isinstance(active, dict) else {}

    def evict_cold_caches(self) -> int:
        """Evicts cold admin/log tables from in-memory cache so RAM stays lean on Render Free Tier."""
        return self._evict_tables(self.COLD_TABLES)

    def evict_idle_caches(self, max_idle_seconds: float = 90.0) -> int:
        """Evicts non-essential cached tables idle for at least max_idle_seconds."""
        now = time.monotonic()
        exempt = {"settings", "active_matches"}
        stale = [
            tbl
            for tbl in list(self._cache.keys())
            if tbl not in exempt and (max_idle_seconds <= 0 or (now - self._cache_access.get(tbl, 0.0)) >= max_idle_seconds)
        ]
        return self._evict_tables(stale)

    def __init__(self, data_dir: Optional[Path] = None, backup_dir: Optional[Path] = None, database_url: Optional[str] = None):
        self.data_dir = data_dir or settings.DATA_DIR
        self.backup_dir = backup_dir or settings.BACKUP_DIR
        # When tests pass an explicit tmp data_dir without database_url, keep them local JSON isolated
        if database_url is not None:
            self.database_url: Optional[str] = database_url.strip() or None
        elif data_dir is not None:
            self.database_url = None
        else:
            raw_url = settings.DATABASE_URL
            self.database_url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip() else None

        self._pg_pool = None
        self._pg_init_lock: Optional[asyncio.Lock] = None
        self._pg_failed: bool = False
        self._cache: Dict[str, Any] = {}
        self._cache_access: Dict[str, float] = {}
        self._last_written_digest: Dict[str, bytes] = {}
        self._table_versions: Dict[str, int] = {}
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backup_manager = BackupManager(self.data_dir, self.backup_dir, settings.MAX_BACKUP_COPIES)
        self.initialize_tables()

    @property
    def using_external_db(self) -> bool:
        return bool(self.database_url and not self._pg_failed)

    @staticmethod
    def _normalize_pg_url(url: str) -> str:
        from urllib.parse import quote, unquote
        clean = url.strip().strip('"').strip("'")
        if clean.startswith("postgres://"):
            clean = "postgresql://" + clean[len("postgres://"):]
        if "://" in clean:
            scheme, rest = clean.split("://", 1)
            if "@" in rest:
                userinfo, host_part = rest.rsplit("@", 1)
                if ":" in userinfo:
                    user, raw_pw = userinfo.split(":", 1)
                    if raw_pw.startswith("[") and raw_pw.endswith("]") and raw_pw != "[YOUR-PASSWORD]":
                        raw_pw = raw_pw[1:-1]
                    encoded_pw = quote(unquote(raw_pw), safe="")
                    clean = f"{scheme}://{user}:{encoded_pw}@{host_part}"
        return clean

    async def _get_pg_pool(self):
        if not self.database_url or self._pg_failed:
            return None
        if self._pg_pool is not None:
            return self._pg_pool
        if time.monotonic() < getattr(self, "_pg_retry_after", 0.0):
            return None  # recent reconnect failure: serve from cache/JSON briefly instead of stalling

        if self._pg_init_lock is None:
            self._pg_init_lock = asyncio.Lock()

        async with self._pg_init_lock:
            if self._pg_pool is not None:
                return self._pg_pool
            safe_host = "unknown"
            try:
                import asyncpg
                dsn = self._normalize_pg_url(self.database_url)
                if "@" in dsn:
                    safe_host = dsn.rsplit("@", 1)[1].split("/", 1)[0].split("?", 1)[0]
                if "[YOUR-PASSWORD]" in dsn:
                    raise ValueError("DATABASE_URL still contains the placeholder [YOUR-PASSWORD]")
                connect_kwargs: Dict[str, Any] = {
                    "min_size": 1,
                    "max_size": 2,
                    "max_inactive_connection_lifetime": 60.0,  # Neon/Supabase drop idle conns early; recycle before that
                    "command_timeout": self.PG_OP_TIMEOUT,
                    "timeout": 15.0,
                    "statement_cache_size": 0,  # Compatible with Supabase/PgBouncer transaction poolers
                }
                if "localhost" not in safe_host and "127.0.0.1" not in safe_host and "sslmode=" not in dsn:
                    connect_kwargs["ssl"] = "require"
                pool = await asyncio.wait_for(asyncpg.create_pool(dsn, **connect_kwargs), timeout=25.0)
                async with pool.acquire(timeout=self.PG_OP_TIMEOUT) as conn:
                    await asyncio.wait_for(conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS bot_tables (
                            table_name TEXT PRIMARY KEY,
                            payload JSONB NOT NULL,
                            updated_at DOUBLE PRECISION NOT NULL
                        )
                        """
                    ), timeout=self.PG_OP_TIMEOUT)
                self._pg_pool = pool
                self._pg_ever_connected = True
                logger.info(f"Connected to external PostgreSQL database ({safe_host}, bot_tables ready).")
                return self._pg_pool
            except Exception as e:
                if safe_host.startswith("db.") and ".supabase.co" in safe_host:
                    logger.error(
                        f"External PostgreSQL DNS/network error for '{safe_host}': {e}. "
                        f"Supabase Direct (db.*.supabase.co) is IPv6-only; use Session/Transaction Pooler (*.pooler.supabase.com) in Render DATABASE_URL."
                    )
                else:
                    logger.error(f"External PostgreSQL connection failed for '{safe_host}', falling back to local JSON: {e}")
                if getattr(self, "_pg_ever_connected", False):
                    # Transient outage after a good connection: retry in 20s rather than disabling Postgres forever
                    self._pg_retry_after = time.monotonic() + 20.0
                else:
                    self._pg_failed = True
                return None

    async def init_external_db(self) -> bool:
        """Connects to PostgreSQL (if DATABASE_URL is configured) and seeds any missing tables."""
        pool = await self._get_pg_pool()
        if not pool:
            return False
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT table_name FROM bot_tables")
                existing = {r["table_name"] for r in rows}
                now = time.time()
                for table in self.DEFAULT_SCHEMAS:
                    if table not in existing:
                        seed_data = self.load_sync(table)
                        await conn.execute(
                            """
                            INSERT INTO bot_tables (table_name, payload, updated_at)
                            VALUES ($1, $2::jsonb, $3)
                            ON CONFLICT (table_name) DO NOTHING
                            """,
                            table,
                            json.dumps(seed_data, ensure_ascii=False),
                            now,
                        )
            return True
        except Exception as e:
            logger.error(f"Failed seeding external DB tables: {e}")
            return False

    async def close(self):
        """Cleanly closes external DB connection pool on shutdown."""
        if self._pg_pool is not None:
            try:
                await self._pg_pool.close()
            except Exception:
                pass
            self._pg_pool = None

    PG_OP_TIMEOUT: float = 8.0

    async def _reset_pg_pool(self):
        """Drop a stalled/stale pool so the next call reconnects instead of hanging forever."""
        pool, self._pg_pool = self._pg_pool, None
        if pool is not None:
            try:
                pool.terminate()
            except Exception:
                try:
                    await asyncio.wait_for(pool.close(), timeout=2.0)
                except Exception:
                    pass

    async def _pg_fetch_payload(self, pool, table: str):
        async def _op():
            async with pool.acquire(timeout=self.PG_OP_TIMEOUT) as conn:
                return await conn.fetchrow("SELECT payload FROM bot_tables WHERE table_name = $1", table)
        return await asyncio.wait_for(_op(), timeout=self.PG_OP_TIMEOUT + 2.0)

    async def _pg_upsert_payload(self, pool, table: str, payload_str: str, only_if_missing: bool = False):
        conflict = "DO NOTHING" if only_if_missing else "DO UPDATE SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at"
        async def _op():
            async with pool.acquire(timeout=self.PG_OP_TIMEOUT) as conn:
                await conn.execute(
                    f"""
                    INSERT INTO bot_tables (table_name, payload, updated_at)
                    VALUES ($1, $2::jsonb, $3)
                    ON CONFLICT (table_name) {conflict}
                    """,
                    table, payload_str, time.time(),
                )
        await asyncio.wait_for(_op(), timeout=self.PG_OP_TIMEOUT + 2.0)

    def get_file_path(self, table: str) -> Path:
        return self.data_dir / f"{table}.json"

    def initialize_tables(self):
        """Creates any missing JSON files with their default schema."""
        for table, default_content in self.DEFAULT_SCHEMAS.items():
            file_path = self.get_file_path(table)
            if not file_path.exists():
                self._atomic_write_sync(file_path, default_content)
                logger.info(f"Initialized table file: {file_path.name}")

    @staticmethod
    def _serialize_bytes(data: Any) -> bytes:
        """Uses C orjson (when installed) or CPython _json to serialize directly to UTF-8 bytes."""
        if _orjson is not None:
            try:
                return _orjson.dumps(data, option=_orjson.OPT_NON_STR_KEYS)
            except TypeError:
                pass
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    @staticmethod
    def _serialize_json_str(data: Any) -> str:
        """Uses CPython's C _json encoder (or orjson) instead of Python's pure-Python dump iterator."""
        return JSONDatabaseManager._serialize_bytes(data).decode("utf-8")

    @staticmethod
    def _loads_bytes(raw: bytes) -> Any:
        if _orjson is not None:
            return _orjson.loads(raw)
        return json.loads(raw)

    def _atomic_write_sync(self, file_path: Path, data: Any, payload_bytes: Optional[bytes] = None):
        """Synchronous atomic binary file write using pre-serialized UTF-8 bytes and atomic rename."""
        raw = payload_bytes if payload_bytes is not None else self._serialize_bytes(data)
        temp_file = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=self.data_dir, delete=False) as tf:
                temp_file = Path(tf.name)
                tf.write(raw)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(temp_file, file_path)
        except Exception as e:
            if temp_file and temp_file.exists():
                try:
                    temp_file.unlink()
                except OSError:
                    pass
            logger.error(f"Atomic write error for {file_path}: {e}")
            raise e

    def load_sync(self, table: str) -> Any:
        """Synchronously loads table content with recovery fallback."""
        file_path = self.get_file_path(table)
        lock = locker.get_thread_lock(table)
        with lock:
            if not file_path.exists():
                default_data = self.DEFAULT_SCHEMAS.get(table, {})
                self._atomic_write_sync(file_path, default_data)
                return default_data

            try:
                with open(file_path, "rb") as f:
                    return self._loads_bytes(f.read())
            except (json.JSONDecodeError, ValueError, OSError, UnicodeDecodeError) as e:
                logger.error(f"Corruption detected in {table}.json: {e}. Attempting backup recovery...")
                restored = self.backup_manager.restore_latest_backup(f"{table}.json")
                if restored:
                    with open(file_path, "rb") as f:
                        return self._loads_bytes(f.read())
                else:
                    logger.warning(f"Recovery failed for {table}.json. Reinitializing with default schema.")
                    default_data = self.DEFAULT_SCHEMAS.get(table, {})
                    self._atomic_write_sync(file_path, default_data)
                    return default_data

    def save_sync(self, table: str, data: Any, payload_bytes: Optional[bytes] = None):
        """Synchronously saves table data atomically with thread lock."""
        file_path = self.get_file_path(table)
        lock = locker.get_thread_lock(table)
        with lock:
            self._atomic_write_sync(file_path, data, payload_bytes=payload_bytes)

    async def load(self, table: str) -> Any:
        """Asynchronously loads table data using in-memory cache with external DB / disk fallback."""
        if table in self._cache:
            self._cache_access[table] = time.monotonic()
            return self._cache[table]

        async_lock = locker.get_async_lock(table)
        async with async_lock:
            if table in self._cache:
                self._cache_access[table] = time.monotonic()
                return self._cache[table]

            pool = await self._get_pg_pool()
            if pool is not None:
                try:
                    row = await self._pg_fetch_payload(pool, table)
                    if row is not None:
                        raw = row["payload"]
                        data = json.loads(raw) if isinstance(raw, str) else raw
                        return self._set_cache(table, data)
                    # Missing table row: seed from local JSON or default schema
                    data = self.load_sync(table)
                    await self._pg_upsert_payload(pool, table, json.dumps(data, ensure_ascii=False), only_if_missing=True)
                    return self._set_cache(table, data)
                except Exception as e:
                    logger.warning(f"External DB load failed for '{table}', falling back to JSON: {e!r}")
                    await self._reset_pg_pool()

            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, self.load_sync, table)
            return self._set_cache(table, data)

    async def save(self, table: str, data: Any):
        """Asynchronously writes table data to external DB (or local atomic JSON) and updates cache."""
        if table in self.LOG_CAP_TABLES and isinstance(data, list):
            cap = self.LOG_CAP_TABLES[table]
            if len(data) > cap:
                data = data[-cap:]

        self._set_cache(table, data)
        self._table_versions[table] = self._table_versions.get(table, 0) + 1
        async_lock = locker.get_async_lock(table)
        async with async_lock:
            payload_bytes = self._serialize_bytes(data)
            digest = hashlib.blake2b(payload_bytes, digest_size=16).digest()
            pool = await self._get_pg_pool()
            if self._last_written_digest.get(table) == digest and (pool is not None or self.get_file_path(table).exists()):
                return
            if pool is not None:
                try:
                    await self._pg_upsert_payload(pool, table, payload_bytes.decode("utf-8"))
                    self._last_written_digest[table] = digest
                    return
                except Exception as e:
                    logger.warning(f"External DB save failed for '{table}', falling back to JSON: {e!r}")
                    await self._reset_pg_pool()

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self.save_sync, table, data, payload_bytes)
            self._last_written_digest[table] = digest

    # Helper operations
    async def get(self, table: str, key: str, default: Any = None) -> Any:
        data = await self.load(table)
        if isinstance(data, dict):
            return data.get(str(key), default)
        return default

    async def set(self, table: str, key: str, value: Any):
        data = await self.load(table)
        if not isinstance(data, dict):
            raise ValueError(f"Table {table} is a list, not a dictionary.")
        data[str(key)] = value
        await self.save(table, data)

    async def delete(self, table: str, key: str) -> bool:
        data = await self.load(table)
        if isinstance(data, dict) and str(key) in data:
            del data[str(key)]
            await self.save(table, data)
            return True
        return False

    async def append(self, table: str, item: Any):
        data = await self.load(table)
        if not isinstance(data, list):
            raise ValueError(f"Table {table} is a dictionary, not a list.")
        data.append(item)
        await self.save(table, data)

    async def filter_list(self, table: str, predicate) -> List[Any]:
        data = await self.load(table)
        if not isinstance(data, list):
            return []
        return [item for item in data if predicate(item)]

    async def create_backup(self, label: str = "") -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self.backup_manager.create_backup, label)

# Global singleton database manager instance
db = JSONDatabaseManager()
