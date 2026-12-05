import time
from typing import Any, Dict, Optional, List
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from database.json_manager import db
from backend.authentication.auth import verify_token
from game_engine.models import MatchStatus

router = APIRouter(prefix="/api/matches", tags=["Matches"])

class OverrideMatchRequest(BaseModel):
    winner_id: int
    winner_username: str
    reason: str

@router.get("")
async def get_matches(status: Optional[str] = None, tournament_id: Optional[str] = None, auth: dict = Depends(verify_token)):
    matches = await db.load_all_matches()
    result = list(matches.values())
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
        matches = await db.load("matches")
        match = matches.get(match_id)
    if not match:
        raise HTTPException(status_code=404, detail="Match not found")
    
    # Ball by ball history (include buffered in-memory balls not yet flushed to disk)
    from bot.services.game_service import GameService
    balls = await db.load("ball_history")
    match_balls = [b for b in balls if isinstance(b, dict) and b.get("match_id") == match_id]
    seen_ball_ids = {b.get("ball_id") for b in match_balls if b.get("ball_id")}
    for b in GameService._pending_balls:
        if isinstance(b, dict) and b.get("match_id") == match_id:
            bid = b.get("ball_id")
            if not bid or bid not in seen_ball_ids:
                match_balls.append(b)
                if bid:
                    seen_ball_ids.add(bid)
    return {
        "match": match,
        "ball_history": match_balls
    }

async def _update_and_archive_match(match_id: str, mutator) -> Dict[str, Any]:
    """Find match in `active_matches` or `matches`, apply terminal update, and archive under `matches`."""
    active_matches = await db.load("active_matches")
    matches = await db.load("matches")
    match_dict = None
    removed_from_active = False
    if isinstance(active_matches, dict) and match_id in active_matches:
        match_dict = active_matches.pop(match_id)
        removed_from_active = True
    elif isinstance(matches, dict) and match_id in matches:
        match_dict = matches[match_id]
    if not isinstance(match_dict, dict):
        raise HTTPException(status_code=404, detail="Match not found")

    mutator(match_dict)
    matches[match_id] = match_dict
    if removed_from_active:
        await db.save("active_matches", active_matches)
    await db.save("matches", matches)

    from bot.services.game_service import GameService
    GameService.cleanup_match_cache(match_id)
    return match_dict


@router.post("/{match_id}/cancel")
async def cancel_match(match_id: str, auth: dict = Depends(verify_token)):
    def _cancel(m: Dict[str, Any]) -> None:
        m["status"] = MatchStatus.ABANDONED.value
        m["result_text"] = "Match cancelled by Admin."

    await _update_and_archive_match(match_id, _cancel)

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

    await _update_and_archive_match(match_id, _override)

    await db.append("audit_logs", {
        "actor": auth.get("sub", "admin"),
        "action": "override_match_result",
        "target": match_id,
        "reason": req.reason,
        "details": f"Winner overridden to @{req.winner_username}",
        "timestamp": time.time()
    })
    return {"message": "Match result overridden successfully."}
