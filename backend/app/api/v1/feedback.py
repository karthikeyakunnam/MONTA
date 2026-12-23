"""
MONTA API v1 — User Feedback & Learning Endpoints (M7)
======================================================
Endpoints for:
- Submitting edit ratings and feedback
- Querying learned preferences
- Retrieving liked examples for retrieval-augmented generation
- Resetting personalization data (GDPR Right to be Forgotten)
- Exporting recorded user data
"""

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.audit import record_audit_event
from app.dependencies import current_user_id
from memory.feedback_loop import FeedbackLoop

logger = logging.getLogger("monta.api.v1.feedback")

router = APIRouter()
_feedback_loop = FeedbackLoop()


class FeedbackSubmission(BaseModel):
    project_id: str
    edit_id: str
    liked: bool
    rating: float = Field(0.0, ge=0.0, le=10.0)
    tags: Optional[List[str]] = None
    comment: Optional[str] = ""
    model_used: Optional[str] = ""
    style: Optional[str] = ""
    prompt_summary: Optional[str] = ""
    project_type: Optional[str] = None
    story_pattern: Optional[str] = None
    pace: Optional[str] = None
    emotion: Optional[str] = None
    narrative_quality: Optional[float] = Field(None, ge=0.0, le=10.0)
    pacing: Optional[float] = Field(None, ge=0.0, le=10.0)
    shot_relevance: Optional[float] = Field(None, ge=0.0, le=10.0)
    audio_sync: Optional[float] = Field(None, ge=0.0, le=10.0)
    notes: Optional[str] = None


@router.post("/")
async def submit_feedback(
    body: FeedbackSubmission,
    user_id: str = Depends(current_user_id),
):
    """Submit user feedback for an edit."""
    try:
        rubric = {
            k: v
            for k, v in (
                ("narrative_quality", body.narrative_quality),
                ("pacing", body.pacing),
                ("shot_relevance", body.shot_relevance),
                ("audio_sync", body.audio_sync),
            )
            if v is not None
        }
        effective_rating = body.rating
        if effective_rating == 0.0 and rubric:
            effective_rating = round(sum(rubric.values()) / len(rubric), 2)

        comment_parts = [p for p in (body.comment, body.notes) if p]
        combined_comment = "\n".join(comment_parts)

        record = await _feedback_loop.process_feedback(
            user_id=user_id,
            project_id=body.project_id,
            edit_id=body.edit_id,
            liked=body.liked,
            rating=effective_rating,
            tags=body.tags,
            comment=combined_comment,
            model_used=body.model_used or "",
            style=body.style or "",
            prompt_summary=body.prompt_summary or "",
            project_type=body.project_type,
            story_pattern=body.story_pattern,
            pace=body.pace,
            emotion=body.emotion,
        )
        response = {
            "status": "recorded",
            "dedup_key": record.dedup_key,
            "timestamp": record.timestamp,
        }
        if rubric:
            response["rubric"] = rubric
        if body.notes is not None:
            response["notes"] = body.notes
        return response
    except Exception as e:
        logger.error("Failed to process feedback: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/preferences")
async def get_preferences(
    user_id: str = Depends(current_user_id),
):
    """Get aggregated preferences learned for the requesting user."""
    try:
        prefs = await _feedback_loop.get_user_preferences(user_id)
        return {"user_id": user_id, "preferences": prefs}
    except Exception as e:
        logger.error("Failed to retrieve preferences: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/liked")
async def get_liked(
    limit: int = Query(10, ge=1, le=50),
    user_id: str = Depends(current_user_id),
):
    """Get liked edit examples for the user."""
    try:
        examples = await _feedback_loop.get_liked_examples(user_id, limit=limit)
        return {"user_id": user_id, "liked_examples": examples}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/reset")
async def reset_preferences(
    user_id: str = Depends(current_user_id),
):
    """Delete all recorded feedback for this user (privacy reset)."""
    try:
        deleted = await _feedback_loop.reset_user(user_id)
        record_audit_event(
            "gdpr.reset",
            actor=user_id,
            resource="user_feedback",
            resource_id=user_id,
            metadata={"deleted": deleted},
        )
        return {"user_id": user_id, "reset": deleted}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/export")
async def export_data(
    user_id: str = Depends(current_user_id),
):
    """Export all user data (GDPR compliance)."""
    try:
        data = await _feedback_loop.export_user_data(user_id)
        record_audit_event(
            "gdpr.export",
            actor=user_id,
            resource="user_feedback",
            resource_id=user_id,
        )
        return data
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
