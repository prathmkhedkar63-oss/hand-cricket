import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from config.settings import settings
from database.json_manager import db


@dataclass(frozen=True)
class SettingSpec:
    """Metadata and validation constraints for a runtime bot setting."""

    key: str
    category: str
    label: str
    kind: str  # "bool", "int", "float"
    default: Any
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    presets: Tuple[Any, ...] = ()
    owner_only: bool = False
    unit: str = ""
    description: str = ""


SETTING_SPECS: Dict[str, SettingSpec] = {
    # 1. Bot & Mode Access Toggles
    "bot_enabled": SettingSpec(
        key="bot_enabled",
        category="modes",
        label="Bot Power (Master On/Off)",
        kind="bool",
        default=True,
        owner_only=True,
        description="Owner switch: when OFF, regular players are paused.",
    ),
    "maintenance_mode": SettingSpec(
        key="maintenance_mode",
        category="modes",
        label="Maintenance Mode",
        kind="bool",
        default=False,
        description="Pause new games/tournaments while active matches finish.",
    ),
    "matchmaking_enabled": SettingSpec(
        key="matchmaking_enabled",
        category="modes",
        label="Public Matchmaking",
        kind="bool",
        default=True,
        description="Allow launching new public Solo, Host, or Bot 1v1 games.",
    ),
    "solo_mode_enabled": SettingSpec(
        key="solo_mode_enabled",
        category="modes",
        label="Solo Rotation Mode",
        kind="bool",
        default=True,
        description="Allow /start_solo and Solo Arena matches.",
    ),
    "host_mode_enabled": SettingSpec(
        key="host_mode_enabled",
        category="modes",
        label="Host Team Mode",
        kind="bool",
        default=True,
        description="Allow /start_tournament and Host Team cups.",
    ),
    "bot_1v1_enabled": SettingSpec(
        key="bot_1v1_enabled",
        category="modes",
        label="Smart Bot 1v1",
        kind="bool",
        default=True,
        description="Allow /challenge_bot and Play vs Bot buttons.",
    ),
    "dispute_auto_pause": SettingSpec(
        key="dispute_auto_pause",
        category="modes",
        label="Dispute Auto-Pause",
        kind="bool",
        default=True,
        description="Automatically pause matches flagged under dispute.",
    ),

    # 2. Match & Tournament Rules
    "max_balls": SettingSpec(
        key="max_balls",
        category="rules",
        label="Default Balls / Innings",
        kind="int",
        default=settings.DEFAULT_MAX_BALLS,
        min_val=0,
        max_val=120,
        presets=(12, 24, 36, 60, 0),
        unit=" balls",
        description="Deliveries per innings (6 balls = 1 over; 0 = unlimited).",
    ),
    "innings_limit": SettingSpec(
        key="innings_limit",
        category="rules",
        label="Innings Per Match",
        kind="int",
        default=settings.DEFAULT_INNINGS_LIMIT,
        min_val=1,
        max_val=2,
        presets=(1, 2),
        description="1 = single innings; 2 = chase format.",
    ),
    "wickets_limit": SettingSpec(
        key="wickets_limit",
        category="rules",
        label="Wickets Per Innings",
        kind="int",
        default=settings.DEFAULT_WICKETS_LIMIT,
        min_val=1,
        max_val=10,
        presets=(1, 2, 3, 5, 10),
        unit=" wkts",
        description="Default wickets before innings ends.",
    ),
    "turn_timeout_seconds": SettingSpec(
        key="turn_timeout_seconds",
        category="rules",
        label="Turn Timeout",
        kind="int",
        default=60,
        min_val=15,
        max_val=300,
        presets=(30, 45, 60, 90, 120),
        unit="s",
        description="Seconds before turn timeout penalty applies.",
    ),
    "solo_countdown_seconds": SettingSpec(
        key="solo_countdown_seconds",
        category="rules",
        label="Solo Lobby Countdown",
        kind="int",
        default=settings.SOLO_TOURNAMENT_COUNTDOWN_SECONDS,
        min_val=15,
        max_val=600,
        presets=(30, 60, 90, 120, 180),
        unit="s",
        description="Registration timer before Solo Cup bracket starts.",
    ),

    # 3. Anti-Spam & Flood Protection
    "antispam_enabled": SettingSpec(
        key="antispam_enabled",
        category="spam",
        label="Anti-Spam Guard",
        kind="bool",
        default=True,
        description="Master flood & rate-limit middleware protection.",
    ),
    "dm_digit_limit_seconds": SettingSpec(
        key="dm_digit_limit_seconds",
        category="spam",
        label="DM Bowl Cooldown",
        kind="float",
        default=0.25,
        min_val=0.0,
        max_val=2.0,
        presets=(0.15, 0.25, 0.4, 0.75),
        unit="s",
        description="Minimum gap between rapid DM bowling numbers.",
    ),
    "dm_digit_flood_count": SettingSpec(
        key="dm_digit_flood_count",
        category="spam",
        label="DM Burst Limit (5s)",
        kind="int",
        default=12,
        min_val=4,
        max_val=50,
        presets=(8, 12, 16, 24),
        description="DM numbers allowed in 5s before temporary mute.",
    ),
    "rate_limit_seconds": SettingSpec(
        key="rate_limit_seconds",
        category="spam",
        label="Command Spacing",
        kind="float",
        default=0.4,
        min_val=0.0,
        max_val=3.0,
        presets=(0.2, 0.4, 0.8, 1.2),
        unit="s",
        description="Minimum gap between general messages/commands.",
    ),
    "heavy_cmd_cooldown": SettingSpec(
        key="heavy_cmd_cooldown",
        category="spam",
        label="Heavy Cmd Cooldown",
        kind="float",
        default=2.0,
        min_val=0.0,
        max_val=15.0,
        presets=(0.0, 1.0, 2.0, 4.0),
        unit="s",
        description="Cooldown on /score, /card, /leaderboard, and launches.",
    ),

    # 4. Media, Backups & RAM
    "media_images_enabled": SettingSpec(
        key="media_images_enabled",
        category="media",
        label="Scorecards & Images",
        kind="bool",
        default=True,
        description="Send rendered scoreboard & trophy images (OFF = text-only).",
    ),
    "media_videos_enabled": SettingSpec(
        key="media_videos_enabled",
        category="media",
        label="MP4 Celebration Clips",
        kind="bool",
        default=True,
        description="Send wicket/six/boundary animation clips.",
    ),
    "backup_interval_minutes": SettingSpec(
        key="backup_interval_minutes",
        category="media",
        label="Auto-Backup Interval",
        kind="int",
        default=settings.BACKUP_INTERVAL_MINUTES,
        min_val=0,
        max_val=1440,
        presets=(30, 60, 120, 0),
        unit="m",
        description="Target minutes between scheduled backups (0 = off).",
    ),
    "max_backup_copies": SettingSpec(
        key="max_backup_copies",
        category="media",
        label="Max Retained Backups",
        kind="int",
        default=settings.MAX_BACKUP_COPIES,
        min_val=1,
        max_val=50,
        presets=(5, 10, 20),
        description="Maximum rotated backup files kept on disk.",
    ),
    "ram_soft_watermark_mb": SettingSpec(
        key="ram_soft_watermark_mb",
        category="media",
        label="RAM Cleanup Watermark",
        kind="float",
        default=250.0,
        min_val=128.0,
        max_val=512.0,
        presets=(190.0, 220.0, 250.0, 300.0),
        unit=" MB",
        description="Trigger aggressive cache eviction above this RSS MB.",
    ),
}

SETTING_CATEGORIES: Dict[str, str] = {
    "modes": "🔘 Bot & Modes",
    "rules": "🏏 Rules",
    "spam": "🛡️ Anti-Spam",
    "media": "🎬 Media & RAM",
}


class AdminSettingsService:
    """Unified settings validator, persistence helper, and live runtime synchronizer."""

    @classmethod
    def get_defaults(cls) -> Dict[str, Any]:
        return {k: spec.default for k, spec in SETTING_SPECS.items()}

    @classmethod
    def merge_with_defaults(cls, raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = cls.get_defaults()
        if isinstance(raw, dict):
            merged.update(raw)
        return merged

    @classmethod
    async def load_settings(cls) -> Dict[str, Any]:
        raw = await db.load("settings")
        merged = cls.merge_with_defaults(raw if isinstance(raw, dict) else None)
        cls.apply_runtime(merged)
        return merged

    @classmethod
    def parse_value(cls, key: str, raw: Any) -> Any:
        spec = SETTING_SPECS.get(key)
        if not spec:
            raise ValueError(f"Unknown setting key: {key}")

        if spec.kind == "bool":
            if isinstance(raw, bool):
                return raw
            txt = str(raw).strip().lower()
            if txt in {"1", "true", "yes", "on", "enable", "enabled"}:
                return True
            if txt in {"0", "false", "no", "off", "disable", "disabled"}:
                return False
            raise ValueError(f"{spec.label} expects true/false or on/off.")

        if spec.kind == "int":
            txt = str(raw).strip().lower()
            if key == "max_balls" and txt in {"unlimited", "inf", "none"}:
                val = 0
            else:
                try:
                    val = int(float(txt))
                except Exception as exc:
                    raise ValueError(f"{spec.label} expects a whole number.") from exc
            if key == "max_balls" and val != 0 and (val < 6 or val > 120):
                raise ValueError("max_balls must be 0 (unlimited) or between 6 and 120.")
            if spec.min_val is not None and val < int(spec.min_val):
                raise ValueError(f"{spec.label} minimum is {int(spec.min_val)}.")
            if spec.max_val is not None and val > int(spec.max_val):
                raise ValueError(f"{spec.label} maximum is {int(spec.max_val)}.")
            return val

        if spec.kind == "float":
            try:
                val = round(float(str(raw).strip()), 2)
            except Exception as exc:
                raise ValueError(f"{spec.label} expects a number.") from exc
            if spec.min_val is not None and val < float(spec.min_val):
                raise ValueError(f"{spec.label} minimum is {spec.min_val:g}.")
            if spec.max_val is not None and val > float(spec.max_val):
                raise ValueError(f"{spec.label} maximum is {spec.max_val:g}.")
            return val

        return raw

    @classmethod
    def format_value(cls, spec: SettingSpec, val: Any) -> str:
        if spec.kind == "bool":
            return "ON ✅" if bool(val) else "OFF ❌"
        if spec.key == "max_balls":
            iv = int(val or 0)
            return "Unlimited (0)" if iv == 0 else f"{iv} balls ({iv // 6} ov)" if iv % 6 == 0 else f"{iv} balls"
        if spec.key == "backup_interval_minutes" and int(val or 0) == 0:
            return "OFF (0m)"
        if spec.kind == "float":
            return f"{float(val):g}{spec.unit}"
        return f"{int(val)}{spec.unit}"

    @classmethod
    def format_preset(cls, spec: SettingSpec, val: Any) -> str:
        if spec.key == "max_balls":
            iv = int(val)
            return "∞ Unlimited" if iv == 0 else f"{iv // 6} Ov ({iv})"
        if spec.key == "innings_limit":
            return f"{val} Inn"
        if spec.key == "wickets_limit":
            return f"{val} Wkt" if val == 1 else f"{val} Wkts"
        if spec.key == "backup_interval_minutes" and int(val) == 0:
            return "Off"
        if spec.kind == "float":
            return f"{float(val):g}{spec.unit}"
        return f"{val}{spec.unit}"

    @classmethod
    def specs_for_category(cls, category: str) -> List[SettingSpec]:
        return [s for s in SETTING_SPECS.values() if s.category == category]

    @classmethod
    async def set_setting(
        cls,
        key: str,
        raw_value: Any,
        actor_id: int = 0,
        actor_name: str = "admin",
        sync_runtime: bool = True,
    ) -> Tuple[Dict[str, Any], Any]:
        val = cls.parse_value(key, raw_value)
        current = await db.load("settings")
        if not isinstance(current, dict):
            current = {}
        updated = cls.merge_with_defaults(current)
        updated[key] = val
        await db.save("settings", updated)

        if sync_runtime:
            cls.apply_runtime(updated)

        await db.append(
            "audit_logs",
            {
                "actor_id": actor_id,
                "actor": actor_name,
                "action": "update_setting",
                "target": key,
                "details": {"value": val},
                "timestamp": time.time(),
            },
        )
        return updated, val

    @classmethod
    async def toggle_setting(
        cls,
        key: str,
        actor_id: int = 0,
        actor_name: str = "admin",
    ) -> Tuple[Dict[str, Any], bool]:
        spec = SETTING_SPECS.get(key)
        if not spec or spec.kind != "bool":
            raise ValueError(f"{key} is not a boolean toggle setting.")
        current = await cls.load_settings()
        new_val = not bool(current.get(key, spec.default))
        updated, val = await cls.set_setting(key, new_val, actor_id=actor_id, actor_name=actor_name)
        return updated, bool(val)

    @classmethod
    async def reset_defaults(
        cls,
        preserve_keys: Iterable[str] = ("known_groups", "commands_hash", "media_file_ids", "bot_enabled"),
        actor_id: int = 0,
        actor_name: str = "admin",
    ) -> Dict[str, Any]:
        current = await db.load("settings")
        preserved = {}
        if isinstance(current, dict):
            for k in preserve_keys:
                if k in current:
                    preserved[k] = current[k]
        updated = {**cls.get_defaults(), **preserved}
        await db.save("settings", updated)
        cls.apply_runtime(updated)
        await db.append(
            "audit_logs",
            {
                "actor_id": actor_id,
                "actor": actor_name,
                "action": "reset_default_settings",
                "target": "settings",
                "timestamp": time.time(),
            },
        )
        return updated

    @classmethod
    def apply_runtime(cls, sys_settings: Dict[str, Any]) -> None:
        """Synchronizes active DB settings into in-process runtime components cleanly."""
        if not isinstance(sys_settings, dict):
            return
        try:
            from bot.middlewares.rate_limit_middleware import RateLimitMiddleware

            RateLimitMiddleware.apply_runtime_settings(sys_settings)
        except Exception:
            pass
        try:
            from bot.services.media_service import MediaService

            MediaService.IMAGES_ENABLED = bool(sys_settings.get("media_images_enabled", True))
            MediaService.VIDEOS_ENABLED = bool(sys_settings.get("media_videos_enabled", True))
        except Exception:
            pass
        try:
            from bot.services.game_service import GameService

            tmo = int(sys_settings.get("turn_timeout_seconds", 60) or 60)
            GameService.TURN_TIMEOUT_SECONDS = max(15, min(300, tmo))
        except Exception:
            pass
        try:
            if getattr(db, "backup_manager", None) is not None and "max_backup_copies" in sys_settings:
                db.backup_manager.max_copies = max(1, min(50, int(sys_settings["max_backup_copies"])))
        except Exception:
            pass
