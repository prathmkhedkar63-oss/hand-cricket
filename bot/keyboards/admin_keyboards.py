from functools import lru_cache
from typing import Any, Dict, List, Tuple
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from bot.services.settings_service import (
    AdminSettingsService,
    SETTING_CATEGORIES,
    SettingSpec,
)


def get_admin_dashboard_keyboard() -> InlineKeyboardMarkup:
    """Main /admin dashboard keyboard giving full control across all bot features."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👥 Players", callback_data="admin:players"),
                InlineKeyboardButton(text="🛡️ Hosts & Admins", callback_data="admin:hosts"),
            ],
            [
                InlineKeyboardButton(text="🏆 Tournaments", callback_data="admin:tournaments"),
                InlineKeyboardButton(text="⚔️ Live Matches", callback_data="admin:matches"),
            ],
            [
                InlineKeyboardButton(text="⚙️ All Settings", callback_data="admin:settings"),
                InlineKeyboardButton(text="📈 System & RAM", callback_data="admin:systemstats"),
            ],
            [
                InlineKeyboardButton(text="📢 Broadcast", callback_data="admin:broadcast"),
                InlineKeyboardButton(text="💾 Backup & Groups", callback_data="admin:backup_menu"),
            ],
            [
                InlineKeyboardButton(text="📜 Audit Logs", callback_data="admin:audit"),
                InlineKeyboardButton(text="🧹 Free RAM Now", callback_data="admin:ram_clean"),
            ],
        ]
    )


@lru_cache(maxsize=2)
def get_health_stop_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    """Cached single-button inline keyboard shown under the live owner /health monitor."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛑 Stop Monitoring", callback_data=f"health_stop:{owner_id}")]
        ]
    )


def get_settings_keyboard(sys_settings: Dict[str, Any], active_cat: str, confirm_reset: bool = False) -> InlineKeyboardMarkup:
    """Categorized inline keyboard for editing all runtime bot, game, anti-spam, and media settings."""
    rows: List[List[InlineKeyboardButton]] = []

    # Category tab switcher (2x2 grid)
    cat_keys = list(SETTING_CATEGORIES.keys())
    for i in range(0, len(cat_keys), 2):
        pair = []
        for cat in cat_keys[i : i + 2]:
            lbl = SETTING_CATEGORIES[cat]
            text = f"• {lbl} •" if cat == active_cat else lbl
            pair.append(InlineKeyboardButton(text=text, callback_data=f"admin:st:{cat}"))
        rows.append(pair)

    for spec in AdminSettingsService.specs_for_category(active_cat):
        val = sys_settings.get(spec.key, spec.default)
        if spec.kind == "bool":
            icon = "✅" if bool(val) else "❌"
            state_txt = "ON" if bool(val) else "OFF"
            owner_tag = " 👑" if spec.owner_only else ""
            rows.append([
                InlineKeyboardButton(
                    text=f"{icon} {spec.label}{owner_tag}: {state_txt}",
                    callback_data=f"admin:tg:{active_cat}:{spec.key}",
                )
            ])
        else:
            val_txt = AdminSettingsService.format_value(spec, val)
            rows.append([
                InlineKeyboardButton(
                    text=f"✏️ {spec.label}: {val_txt}",
                    callback_data=f"admin:ed:{spec.key}",
                )
            ])

    if active_cat == "media":
        rows.append([
            InlineKeyboardButton(text="🧹 Clear Media Cache", callback_data="admin:clr_media"),
            InlineKeyboardButton(text="🧹 Clean RAM Now", callback_data="admin:ram_clean"),
        ])

    if confirm_reset:
        rows.append([
            InlineKeyboardButton(text="⚠️ Confirm Reset Defaults", callback_data="admin:rst_ok"),
            InlineKeyboardButton(text="✖️ Cancel", callback_data=f"admin:st:{active_cat}"),
        ])
    else:
        rows.append([
            InlineKeyboardButton(text="↺ Reset Defaults", callback_data="admin:rst_ask"),
            InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_setting_editor_keyboard(spec: SettingSpec, current_val: Any) -> InlineKeyboardMarkup:
    """Preset buttons + custom reply prompt button for numeric settings."""
    rows: List[List[InlineKeyboardButton]] = []
    presets = list(spec.presets)
    for i in range(0, len(presets), 3):
        chunk = []
        for pv in presets[i : i + 3]:
            label = AdminSettingsService.format_preset(spec, pv)
            is_cur = (
                abs(float(current_val) - float(pv)) < 1e-6
                if spec.kind == "float"
                else int(current_val) == int(pv)
            )
            btn_text = f"[{label}]" if is_cur else label
            chunk.append(InlineKeyboardButton(text=btn_text, callback_data=f"admin:sv:{spec.key}:{pv}"))
        rows.append(chunk)

    rows.append([InlineKeyboardButton(text="✏️ Type Custom Value", callback_data=f"admin:pr:{spec.key}")])
    rows.append([
        InlineKeyboardButton(text="⬅️ Back to Category", callback_data=f"admin:st:{spec.category}"),
        InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_players_keyboard(players: List[Tuple[str, Dict[str, Any]]], page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔍 Search Player (@username / ID)", callback_data="admin:pls")]
    ]
    for i in range(0, len(players), 2):
        row = []
        for uid_str, u in players[i : i + 2]:
            icon = "🚫" if u.get("is_banned") else "👤"
            uname = str(u.get("username") or uid_str)[:14]
            row.append(InlineKeyboardButton(text=f"{icon} {uname}", callback_data=f"admin:plv:{uid_str}:{page}"))
        rows.append(row)

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"admin:plp:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"admin:plp:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_player_detail_keyboard(
    uid_str: str,
    is_banned: bool,
    is_host: bool,
    is_admin_flag: bool,
    page: int,
    confirm_reset: bool = False,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text="✅ Unban Player" if is_banned else "🚫 Ban Player",
                callback_data=f"admin:{'plu' if is_banned else 'plb'}:{uid_str}:{page}",
            ),
            InlineKeyboardButton(
                text="🛡️ Revoke Host" if is_host else "🛡️ Grant Host",
                callback_data=f"admin:plh:{uid_str}:{page}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="👑 Revoke Admin" if is_admin_flag else "👑 Make Admin",
                callback_data=f"admin:pla:{uid_str}:{page}",
            ),
        ],
    ]
    if confirm_reset:
        rows.append([
            InlineKeyboardButton(text="⚠️ Confirm Zero Stats", callback_data=f"admin:plrc:{uid_str}:{page}"),
            InlineKeyboardButton(text="✖️ Keep Stats", callback_data=f"admin:plv:{uid_str}:{page}"),
        ])
    else:
        rows.append([
            InlineKeyboardButton(text="🔄 Reset Career Stats", callback_data=f"admin:plra:{uid_str}:{page}")
        ])
    rows.append([
        InlineKeyboardButton(text="⬅️ Players", callback_data=f"admin:plp:{page}"),
        InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_hosts_admins_keyboard(hosts: Dict[str, Any], admins: Dict[str, Any]) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="➕ Add Host", callback_data="admin:hadd"),
            InlineKeyboardButton(text="👑 Add Bot Admin", callback_data="admin:aadd"),
        ]
    ]
    for uid_str, h in list(hosts.items())[:8]:
        if not isinstance(h, dict):
            continue
        active = h.get("is_active", True)
        uname = str(h.get("username") or uid_str)[:16]
        icon = "🟢" if active else "⚪"
        act_lbl = "Revoke" if active else "Activate"
        rows.append([
            InlineKeyboardButton(
                text=f"🛡️ {icon} @{uname} ({act_lbl})",
                callback_data=f"admin:htog:{uid_str}",
            )
        ])
    for key, a in list(admins.items())[:8]:
        if not isinstance(a, dict) or a.get("role") == "superadmin":
            continue
        uname = str(a.get("username") or key)[:16]
        rows.append([
            InlineKeyboardButton(
                text=f"👑 @{uname} (Tap to Revoke)",
                callback_data=f"admin:arev:{key[:45]}",
            )
        ])
    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_tournaments_keyboard(items: List[Tuple[str, Dict[str, Any]]], page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="⚡ + Solo Cup", callback_data="admin:trnew:solo"),
            InlineKeyboardButton(text="🏆 + Host Cup", callback_data="admin:trnew:host"),
        ]
    ]
    for tid, t in items:
        name = str(t.get("name") or tid)[:18]
        st = str(t.get("status") or "?").upper()[:10]
        rows.append([
            InlineKeyboardButton(text=f"🏆 {name} [{st}]", callback_data=f"admin:trv:{tid}")
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"admin:trp:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"admin:trp:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_tournament_detail_keyboard(tid: str, t: Dict[str, Any]) -> InlineKeyboardMarkup:
    status = str(t.get("status") or "").lower()
    mode = str(t.get("mode") or "host").lower()
    rows: List[List[InlineKeyboardButton]] = []
    if mode == "solo" and status == "registration":
        rows.append([InlineKeyboardButton(text="⏱️ Start Countdown", callback_data=f"admin:trgo:{tid}")])
    elif mode == "solo" and status == "countdown":
        rows.append([InlineKeyboardButton(text="⏹️ Cancel Countdown", callback_data=f"admin:trstop:{tid}")])
    elif mode == "host" and status in {"registration", "countdown"}:
        rows.append([InlineKeyboardButton(text="🚀 Set Tournament Active", callback_data=f"admin:tract:{tid}")])
    if status != "archived":
        rows.append([InlineKeyboardButton(text="🗄️ Archive / End Tournament", callback_data=f"admin:trarc:{tid}")])
    rows.append([
        InlineKeyboardButton(text="⬅️ Tournaments", callback_data="admin:trp:0"),
        InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_matches_keyboard(items: List[Tuple[str, Dict[str, Any]]], page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for mid, m in items:
        p1 = str(m.get("player1_username") or "P1").lstrip("@")[:10]
        p2 = str(m.get("player2_username") or "P2").lstrip("@")[:10]
        st = str(m.get("status") or "?").upper()
        icon = "🔥" if st == "IN_PROGRESS" else ("⏸" if st == "PAUSED" else "•")
        rows.append([
            InlineKeyboardButton(text=f"{icon} {p1} vs {p2} [{st[:6]}]", callback_data=f"admin:mtv:{mid}")
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Prev", callback_data=f"admin:mtp:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Next ▶️", callback_data=f"admin:mtp:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_match_detail_keyboard(mid: str, m: Dict[str, Any]) -> InlineKeyboardMarkup:
    status = str(m.get("status") or "").lower()
    p1 = str(m.get("player1_username") or "P1").lstrip("@")[:14]
    p2 = str(m.get("player2_username") or "P2").lstrip("@")[:14]
    rows: List[List[InlineKeyboardButton]] = []
    if status in {"in_progress", "paused", "innings_break"}:
        rows.append([
            InlineKeyboardButton(
                text="▶️ Resume" if status == "paused" else "⏸️ Pause",
                callback_data=f"admin:mtpr:{mid}",
            ),
            InlineKeyboardButton(text="🛑 Cancel Match", callback_data=f"admin:mtcan:{mid}"),
        ])
        rows.append([
            InlineKeyboardButton(text=f"🏅 Win: {p1}", callback_data=f"admin:mtw1:{mid}"),
            InlineKeyboardButton(text=f"🏅 Win: {p2}", callback_data=f"admin:mtw2:{mid}"),
        ])
    rows.append([
        InlineKeyboardButton(text="⬅️ Matches", callback_data="admin:mtp:0"),
        InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_broadcast_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📣 Broadcast to ALL (DMs + Groups)", callback_data="admin:bc:all")],
            [
                InlineKeyboardButton(text="👤 DMs Only", callback_data="admin:bc:dms"),
                InlineKeyboardButton(text="👥 Groups Only", callback_data="admin:bc:groups"),
            ],
            [InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")],
        ]
    )


def get_backup_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💾 Snapshot Backup Now", callback_data="admin:backup"),
                InlineKeyboardButton(text="📤 Export JSON File", callback_data="admin:export_json"),
            ],
            [
                InlineKeyboardButton(text="👥 Known Groups", callback_data="admin:groups"),
                InlineKeyboardButton(text="🧹 Free RAM Now", callback_data="admin:ram_clean"),
            ],
            [InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")],
        ]
    )


def get_audit_keyboard(page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Newer", callback_data=f"admin:aup:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="Older ▶️", callback_data=f"admin:aup:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_systemstats_keyboard(is_owner: bool = False) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="🧹 Free RAM Now", callback_data="admin:ram_clean"),
            InlineKeyboardButton(text="⚙️ Bot Settings", callback_data="admin:settings"),
        ],
        [InlineKeyboardButton(text="💾 Backup & Groups", callback_data="admin:backup_menu")],
    ]
    if is_owner:
        rows.append([InlineKeyboardButton(text="📡 Start Live /health Monitor", callback_data="admin:live_health")])
    rows.append([InlineKeyboardButton(text="🏠 Dashboard", callback_data="admin:dash")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_prompt_cancel_keyboard(return_cb: str = "admin:dash") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data=return_cb)]]
    )
