import pytest
from httpx import AsyncClient, ASGITransport
from backend.main import app
from config.settings import settings

@pytest.mark.asyncio
async def test_health_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.get("/health")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "healthy"
        assert "ram_mb" in data and (data["ram_mb"] is None or data["ram_mb"] > 0)
        assert "peak_ram_mb" in data
        assert "cpu_pct" in data
        assert "active_matches" in data
        assert "pending_balls" in data
        assert "db_cached_tables" in data

@pytest.mark.asyncio
async def test_admin_auth_and_overview():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Invalid login
        res = await ac.post("/api/auth/login", json={"username": "wrong", "password": "bad"})
        assert res.status_code == 401

        # Valid login
        res = await ac.post("/api/auth/login", json={
            "username": settings.ADMIN_USERNAME,
            "password": settings.ADMIN_PASSWORD
        })
        assert res.status_code == 200
        token = res.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Overview includes live storage & bot transport status
        res_overview = await ac.get("/api/overview", headers=headers)
        assert res_overview.status_code == 200
        data = res_overview.json()
        assert "total_players" in data
        assert "total_tournaments" in data
        assert data["storage_mode"] in ("json", "postgresql")
        assert "storage_label" in data
        assert data["bot_mode"] in ("polling", "webhook")

        # Settings
        res_settings = await ac.get("/api/settings", headers=headers)
        assert res_settings.status_code == 200


@pytest.mark.asyncio
async def test_webhook_broadcast_and_backup_download():
    import json
    from unittest.mock import AsyncMock, MagicMock
    from config.settings import Settings
    from database.json_manager import db

    # 1. Webhook URL resolution for Render vs explicit polling override
    s_auto = Settings(USE_WEBHOOK="auto", BOT_TOKEN="123:abc")
    import os
    old_render = os.environ.get("RENDER_EXTERNAL_URL")
    try:
        os.environ["RENDER_EXTERNAL_URL"] = "https://hand-cricket-xzwd.onrender.com"
        assert s_auto.resolve_webhook_url() == "https://hand-cricket-xzwd.onrender.com/telegram/webhook"
        s_off = Settings(USE_WEBHOOK="false", BOT_TOKEN="123:abc")
        assert s_off.resolve_webhook_url() is None
    finally:
        if old_render is None:
            os.environ.pop("RENDER_EXTERNAL_URL", None)
        else:
            os.environ["RENDER_EXTERNAL_URL"] = old_render

    # 2. Webhook secret validation & Update dispatch
    mock_bot = AsyncMock()
    mock_dp = MagicMock()
    mock_dp.feed_update = AsyncMock()
    old_bot, old_dp, old_secret = app.state.bot, app.state.dp, app.state.webhook_secret
    app.state.bot = mock_bot
    app.state.dp = mock_dp
    app.state.webhook_secret = "secret-xyz"

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            bad_wh = await ac.post(settings.WEBHOOK_PATH, json={"update_id": 1}, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})
            assert bad_wh.status_code == 403

            good_wh = await ac.post(
                settings.WEBHOOK_PATH,
                json={"update_id": 42},
                headers={"X-Telegram-Bot-Api-Secret-Token": "secret-xyz"},
            )
            assert good_wh.status_code == 200
            assert good_wh.json()["ok"] is True
            mock_dp.feed_update.assert_awaited_once()

            # Slow update handler must not block Telegram webhook ACK beyond ~25ms timeout
            import asyncio
            import time
            async def slow_feed(*args, **kwargs):
                await asyncio.sleep(0.15)
            mock_dp.feed_update = AsyncMock(side_effect=slow_feed)
            t0 = time.perf_counter()
            slow_wh = await ac.post(
                settings.WEBHOOK_PATH,
                json={"update_id": 43},
                headers={"X-Telegram-Bot-Api-Secret-Token": "secret-xyz"},
            )
            elapsed = time.perf_counter() - t0
            assert slow_wh.status_code == 200
            assert elapsed < 0.09
            await asyncio.sleep(0.18)

            # 3. Admin Login -> Broadcast & JSON Backup Download
            login_res = await ac.post("/api/auth/login", json={
                "username": settings.ADMIN_USERNAME,
                "password": settings.ADMIN_PASSWORD
            })
            headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

            users = await db.load("users")
            users["990011"] = {"user_id": 990011, "username": "bcastuser", "private_chat_id": 990011, "is_banned": False}
            await db.save("users", users)
            sys_s = await db.load("settings")
            old_groups = list(sys_s.get("known_groups", []))
            sys_s["known_groups"] = [-1009911]
            await db.save("settings", sys_s)

            bc_res = await ac.post("/api/broadcast", json={"message": "IPL Finals Tonight!", "target": "all"}, headers=headers)
            assert bc_res.status_code == 200
            bc_data = bc_res.json()
            assert bc_data["dm_sent"] >= 1
            assert bc_data["group_sent"] >= 1

            dl_res = await ac.get("/api/system/backup/download", headers=headers)
            assert dl_res.status_code == 200
            assert "jplbot_backup_" in dl_res.headers.get("content-disposition", "")
            bundle = json.loads(dl_res.text)
            assert "tables" in bundle and "statistics" in bundle["tables"]
    finally:
        app.state.bot = old_bot
        app.state.dp = old_dp
        app.state.webhook_secret = old_secret
        users = await db.load("users")
        users.pop("990011", None)
        await db.save("users", users)
        sys_s = await db.load("settings")
        if "old_groups" in locals():
            sys_s["known_groups"] = old_groups
            await db.save("settings", sys_s)


@pytest.mark.asyncio
async def test_match_detail_reads_active_matches_only():
    from bot.services.game_service import GameService
    from database.json_manager import db

    mid = "api_live_active_test"
    transport = ASGITransport(app=app)
    try:
        active = await db.load("active_matches")
        active[mid] = {"match_id": mid, "status": "in_progress", "created_at": 1.0}
        await db.save("active_matches", active)

        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            login_res = await ac.post("/api/auth/login", json={
                "username": settings.ADMIN_USERNAME,
                "password": settings.ADMIN_PASSWORD,
            })
            headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}
            detail = await ac.get(f"/api/matches/{mid}", headers=headers)
            assert detail.status_code == 200
            assert detail.json()["match"]["match_id"] == mid
            assert detail.json()["ball_history"] == []
    finally:
        GameService.cleanup_match_cache(mid)
        active = await db.load("active_matches")
        active.pop(mid, None)
        await db.save("active_matches", active)


@pytest.mark.asyncio
async def test_api_reads_and_clears_active_matches_without_archiving():
    from bot.services.game_service import GameService
    from database.json_manager import db
    from game_engine.engine import GameEngine

    mid = "api_active_split_test"
    mid_ovr = "api_override_split_test"
    match = GameEngine.create_match(mid, 101, "Alpha", 202, "Bravo", group_chat_id=101)
    match_ovr = GameEngine.create_match(mid_ovr, 101, "Alpha", 202, "Bravo", group_chat_id=102)
    transport = ASGITransport(app=app)
    try:
        await GameService.save_match(match, flush_disk=True)
        await GameService.save_match(match_ovr, flush_disk=True)
        active_disk = await db.load("active_matches")
        assert mid in active_disk and mid_ovr in active_disk
        assert mid not in await db.load("matches")

        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            login_res = await ac.post("/api/auth/login", json={
                "username": settings.ADMIN_USERNAME,
                "password": settings.ADMIN_PASSWORD,
            })
            headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

            list_res = await ac.get("/api/matches", headers=headers)
            assert list_res.status_code == 200
            assert any(m.get("match_id") == mid for m in list_res.json())

            detail_res = await ac.get(f"/api/matches/{mid}", headers=headers)
            assert detail_res.status_code == 200
            assert detail_res.json()["match"]["match_id"] == mid

            cancel_res = await ac.post(f"/api/matches/{mid}/cancel", headers=headers)
            assert cancel_res.status_code == 200

            ovr_res = await ac.post(
                f"/api/matches/{mid_ovr}/override",
                json={"winner_id": 101, "winner_username": "Alpha", "reason": "test"},
                headers=headers,
            )
            assert ovr_res.status_code == 200

        active_after = await db.load("active_matches")
        matches_after = await db.load("matches")
        assert mid not in active_after and mid_ovr not in active_after
        assert mid not in matches_after and mid_ovr not in matches_after
    finally:
        for clean_id in (mid, mid_ovr):
            GameService.cleanup_match_cache(clean_id)
        active_disk = await db.load("active_matches")
        dirty = False
        for clean_id in (mid, mid_ovr):
            if clean_id in active_disk:
                active_disk.pop(clean_id, None)
                dirty = True
        if dirty:
            await db.save("active_matches", active_disk)
        matches_disk = await db.load("matches")
        if mid in matches_disk or mid_ovr in matches_disk:
            matches_disk.pop(mid, None)
            matches_disk.pop(mid_ovr, None)
            await db.save("matches", matches_disk)


@pytest.mark.asyncio
async def test_lite_health_server_and_zero_bloat_default():
    from unittest.mock import AsyncMock, MagicMock
    from aiogram import Bot
    from aiohttp.test_utils import TestClient, TestServer
    from scripts.run_all import build_lite_health_app

    assert settings.API_ENABLED is False

    bot = MagicMock(spec=Bot)
    bot._jpl_webhook_enabled = True
    dp = MagicMock()
    dp.feed_update = AsyncMock(return_value=None)

    lite_app = build_lite_health_app(bot, dp, webhook_secret="sec123")
    async with TestClient(TestServer(lite_app)) as client:
        res_health = await client.get("/health")
        assert res_health.status == 200
        health_json = await res_health.json()
        assert health_json["status"] == "healthy"
        assert "ram_mb" in health_json
        assert "active_matches" in health_json

        res_root = await client.get("/")
        assert res_root.status == 200
        root_json = await res_root.json()
        assert root_json["status"] == "healthy"

        webhook_path = settings.WEBHOOK_PATH or "/telegram/webhook"
        res_forbidden = await client.post(
            webhook_path,
            json={"update_id": 1001},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        )
        assert res_forbidden.status == 403
        dp.feed_update.assert_not_awaited()

        res_ok = await client.post(
            webhook_path,
            json={"update_id": 1002},
            headers={"X-Telegram-Bot-Api-Secret-Token": "sec123"},
        )
        assert res_ok.status == 200
        assert await res_ok.json() == {"ok": True}
        dp.feed_update.assert_awaited_once()

