import time
from typing import Any, Dict, Optional, List
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from database.json_manager import db
from backend.authentication.auth import verify_token
from game_engine.models import MatchState, MatchStatus

router = APIRouter(prefix="/api/matches", tags=["Matches"])

class OverrideMatchRequest(BaseModel):
    winner_id: int
    winner_username: str
    reason: str

@router.get("")
async def get_matches(status: Optional[str] = None, tournament_id: Optional[str] = None, auth: dict = Depends(verify_token)):
    matches = await db.load("active_matches")
    result = list(matches.values()) if isinstance(matches, dict) else []
    if status:
        result = [m for m in result if m.get("status") == status]
    if tournament_id:
        result = [m for m in result if m.get("tournament_id") == tournament_id]
    return sorted(result, key=lambda x: x.get("created_at", 0), reverse=True)

@router.get("/{match_id}")
async def get_match_detail(match_id: str, auth: dict = Depends(verify_token)):
    active_matches = await db.load("active_matches")
    match = active_matches.get(match_id) if isinstance(active_matches, dict) else None
    if not match:
        raise HTTPException(status_code=404, detail="Match not found")
    return {
        "match": match,
        "ball_history": [],
    }

async def _update_and_remove_active_match(match_id: str, mutator) -> Dict[str, Any]:
    """Find live match in `active_matches`, apply terminal update, and remove without storing match archives."""
    active_matches = await db.load("active_matches")
    if not isinstance(active_matches, dict) or match_id not in active_matches:
        raise HTTPException(status_code=404, detail="Match not found")

    match_dict = active_matches.pop(match_id)
    mutator(match_dict)
    await db.save("active_matches", active_matches)

    from bot.services.game_service import GameService
    GameService.cleanup_match_cache(match_id)
    return match_dict


@router.post("/{match_id}/cancel")
async def cancel_match(match_id: str, auth: dict = Depends(verify_token)):
    def _cancel(m: Dict[str, Any]) -> None:
        m["status"] = MatchStatus.ABANDONED.value
        m["result_text"] = "Match cancelled by Admin."

    await _update_and_remove_active_match(match_id, _cancel)

    await db.append("audit_logs", {
        "actor": auth.get("sub", "admin"),
        "action": "cancel_match",
        "target": match_id,
        "timestamp": time.time()
    })
    return {"message": "Match cancelled."}

@router.post("/{match_id}/override")
async def override_match(match_id: str, req: OverrideMatchRequest, auth: dict = Depends(verify_token)):
    def _override(m: Dict[str, Any]) -> None:
        m["status"] = MatchStatus.COMPLETED.value
        m["winner_id"] = req.winner_id
        m["winner_username"] = req.winner_username
        m["result_text"] = f"Admin override: Won by @{req.winner_username} ({req.reason})"

    match_dict = await _update_and_remove_active_match(match_id, _override)
    try:
        from bot.services.stats_service import StatsService
        m_obj = MatchState(**match_dict)
        await StatsService.update_match_stats(m_obj)
    except Exception:
        pass

    await db.append("audit_logs", {
        "actor": auth.get("sub", "admin"),
        "action": "override_match_result",
        "target": match_id,
        "reason": req.reason,
        "details": f"Winner overridden to @{req.winner_username}",
        "timestamp": time.time()
    })
    return {"message": "Match result overridden successfully."}
