"""
MONTA — Pipeline Worker Tasks
===============================
``tasks.run_pipeline`` is the job the API submits after an upload. It owns the
Layer 3–7 run for one project:

    load project + clips (DB)
      → Layer 3 intent, Layer 4 context, Layer 5 Director (which runs Layer 6 then Layer 7)
      → persist intent, story plan, judge verdict, per-clip intelligence
      → publish a real progress event at every stage transition

Design notes:
* The worker is the only process that imports the pipeline, so the API image stays light.
* It opens its own database engine (a Celery worker is not inside the API's request scope)
  and closes it in a ``finally``.
* Progress is published from the stages themselves, so a percentage is only ever
  "clips analyzed / clips total" — never a timer.
* Failure marks the project ``failed`` with the real error text and publishes it, so the UI
  stops waiting. Celery retries only infrastructure errors (broker/DB), never validation.
"""

import asyncio
import logging
import math
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from celery import Task

from orchestration.stages import resolve_style_sync, run_critic_stage, run_style_stage
from orchestration.state.checkpoints import CheckpointStore
from workers.celery_app import app

logger = logging.getLogger("monta.worker.pipeline")

MAX_RETRIES = 2
RETRY_BACKOFF_S = 10
DURATION_TOLERANCE_ABS_S = 0.5
DURATION_TOLERANCE_RELATIVE = 0.05
DEFAULT_JOB_LOCK_TTL_S = 3600

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class PipelineIdempotencyGuard:
    """Distributed idempotency lock backed by Redis with in-process fallback.

    Prevents duplicate Celery task deliveries for the same ``job_id`` or
    concurrent conflicting runs on the same ``(project_id, prompt_version)``
    from corrupting shared timeline/render outputs.
    """

    _fallback_lock = threading.Lock()
    _fallback_held: dict[str, str] = {}

    def __init__(
        self,
        redis_url: str | None = None,
        *,
        namespace: str = "monta:lock",
        ttl_seconds: int = DEFAULT_JOB_LOCK_TTL_S,
        redis_client=None,
    ):
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.namespace = namespace.rstrip(":")
        self.ttl_seconds = ttl_seconds
        self._redis = redis_client
        self._owns_client = redis_client is None
        self._fallback_active = False

    @property
    def using_fallback(self) -> bool:
        return self._fallback_active

    def job_key(self, job_id: str) -> str:
        return f"{self.namespace}:job:{job_id}"

    def project_revision_key(self, project_id: str, prompt_version: int | str = "active") -> str:
        return f"{self.namespace}:project:{project_id}:v{prompt_version}"

    async def _get_redis(self):
        if self._fallback_active:
            return None
        if self._redis is None:
            try:
                import redis.asyncio as aioredis
            except ImportError:
                self._fallback_active = True
                return None
            self._redis = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=2.0,
            )
            self._owns_client = True
        return self._redis

    async def acquire(self, key: str) -> str | None:
        """Attempt to acquire ``key``. Returns an owner token if acquired, else ``None``."""
        token = uuid.uuid4().hex
        client = await self._get_redis()
        if client is not None:
            try:
                acquired = await client.set(key, token, nx=True, ex=self.ttl_seconds)
                return token if acquired else None
            except Exception as exc:
                logger.warning("Redis idempotency lock unavailable (%s); using in-process fallback", exc)
                self._fallback_active = True
        with self._fallback_lock:
            if key in self._fallback_held:
                return None
            self._fallback_held[key] = token
            return token

    async def release(self, key: str, token: str | None) -> bool:
        """Release ``key`` only if still owned by ``token``."""
        if not token:
            return False
        client = await self._get_redis()
        if client is not None:
            try:
                released = await client.eval(_RELEASE_LOCK_LUA, 1, key, token)
                return bool(released)
            except Exception as exc:
                logger.warning("Redis lock release fallback (%s)", exc)
                self._fallback_active = True
        with self._fallback_lock:
            if self._fallback_held.get(key) == token:
                del self._fallback_held[key]
                return True
            return False

    async def close(self) -> None:
        if self._redis is not None and self._owns_client:
            close_fn = getattr(self._redis, "aclose", None) or getattr(self._redis, "close", None)
            if close_fn is not None:
                res = close_fn()
                if hasattr(res, "__await__"):
                    await res
            self._redis = None


def _duration_limit_notice(requested_s: float | None, planned_s: float, rendered_s: float,
                           platform_max_s: float | None = None) -> str | None:
    """Surface material target shortfalls; transition overlap alone is within tolerance.

    MONTA accepts the larger of 0.5s or 5% duration deviation. That matches the
    output validator and prevents normal xfade overlap from being reported as a
    source limitation.
    """
    if requested_s is None or requested_s <= 0:
        return None
    tolerance = max(DURATION_TOLERANCE_ABS_S, requested_s * DURATION_TOLERANCE_RELATIVE)
    if requested_s - planned_s <= tolerance:
        return None
    platform_limited = (platform_max_s is not None and requested_s > platform_max_s + tolerance
                        and abs(planned_s - platform_max_s) <= max(DURATION_TOLERANCE_ABS_S,
                                                                   platform_max_s * DURATION_TOLERANCE_RELATIVE))
    cause = f"the platform limit ({platform_max_s:.1f}s)" if platform_limited else "available footage"
    return (f"Requested {requested_s:.1f}s; {cause} limited the plan to {planned_s:.1f}s "
            f"({rendered_s:.1f}s rendered after transitions).")


def _settings():
    from app.config import settings

    return settings


def _select_auto_sources(clips, edit_options: dict):
    """Avoid nesting prior MONTA exports in a fresh automatic edit when originals exist."""
    if edit_options.get("manual_timeline") or edit_options.get("include_prior_exports"):
        return list(clips)
    originals = [clip for clip in clips if not re.fullmatch(
        r"monta_edit_proj_[0-9a-f]{12}\.mp4", clip.original_filename or "", re.IGNORECASE)]
    return originals or list(clips)


async def _run(job_id: str, project_id: str, trace_id: str | None) -> dict:
    """Execute Layers 3–7 for one project. Returns a summary for the Celery result backend."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Clip, ClipStatus, Job, JobState, Project, ProjectStatus, Timeline
    from app.services.progress import ProgressEvent, Stage, publish_sync
    from orchestration.pipeline import build_pipeline
    from shared.contracts.clip import ClipSource
    from shared.contracts.context import ContextPack
    from shared.contracts.base import revalidate
    from shared.contracts.intent import IntentAnalysis
    from shared.contracts.story import StoryPlan
    from services.prompt_engine.engine import is_incremental_revision
    from shared.observability.context import bind, new_trace
    from shared.observability.logging import configure_logging

    settings = _settings()
    configure_logging("INFO")
    engine = create_async_engine(settings.DATABASE_URL, pool_pre_ping=True)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    idempotency_guard = PipelineIdempotencyGuard(redis_url=settings.REDIS_URL)
    redis_checkpoints = CheckpointStore(redis_url=settings.REDIS_URL, namespace="monta:pipeline:checkpoints")
    thread_id = f"{project_id}:{job_id}"
    held_locks: list[tuple[str, str]] = []

    async def _checkpoint_stage(stage_name: str, extra: dict | None = None) -> None:
        payload = {
            "project_id": project_id,
            "job_id": job_id,
            "stage": stage_name,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **(extra or {}),
        }
        try:
            await redis_checkpoints.save(
                thread_id,
                payload,
                project_id=project_id,
                step=stage_name,
            )
        except Exception as cp_err:
            logger.warning("Redis checkpoint save failed for %s (%s): %s", thread_id, stage_name, cp_err)

    def publish(stage: Stage, message: str, **kw) -> None:
        publish_sync(settings.REDIS_URL, settings.PROGRESS_CHANNEL_PREFIX, settings.PROGRESS_HISTORY_KEY_PREFIX,
                     settings.PROGRESS_HISTORY_LENGTH,
                     ProgressEvent(project_id=project_id, stage=stage, message=message, job_id=job_id,
                                   trace_id=trace_id, **kw))

    try:
        job_lock_key = idempotency_guard.job_key(job_id)
        job_lock_token = await idempotency_guard.acquire(job_lock_key)
        if job_lock_token is None:
            logger.info("Duplicate task delivery ignored (lock held)", extra={"project_id": project_id, "job_id": job_id})
            return {
                "project_id": project_id,
                "job_id": job_id,
                "status": "duplicate_ignored",
                "detail": "duplicate task delivery ignored; job is already executing",
            }
        held_locks.append((job_lock_key, job_lock_token))

        prior_redis_cp = await redis_checkpoints.load(thread_id)
        resumed_from_stage = prior_redis_cp.get("step") if prior_redis_cp else None
        if resumed_from_stage:
            logger.info("Resuming pipeline from Redis checkpoint stage=%s", resumed_from_stage,
                        extra={"project_id": project_id, "job_id": job_id})

        with new_trace(project_id=project_id), bind(task_id=job_id, agent="pipeline"):
            async with session_maker() as db:
                project = await db.get(Project, project_id)
                if project is None:
                    raise LookupError(f"project {project_id} no longer exists")
                job = await db.get(Job, job_id)
                if job is None:
                    raise LookupError(f"job {job_id} no longer exists")
                if job.state in (JobState.CANCELLED.value, JobState.SUCCEEDED.value, JobState.FAILED.value):
                    return {"project_id": project_id, "job_id": job_id, "status": job.state,
                            "detail": "terminal job ignored by worker"}
                if job.prompt_version is not None and int(job.prompt_version) != int(project.prompt_version or 1):
                    job.state = JobState.CANCELLED.value
                    job.error = "Superseded by a newer project prompt version before worker start."
                    job.finished_at = datetime.now(timezone.utc)
                    await db.commit()
                    return {"project_id": project_id, "job_id": job_id, "status": "stale"}
                active_prompt_version = int(job.prompt_version or project.prompt_version or 1)
                rev_lock_key = idempotency_guard.project_revision_key(project_id, active_prompt_version)
                rev_lock_token = await idempotency_guard.acquire(rev_lock_key)
                if rev_lock_token is None:
                    logger.info("Duplicate project revision ignored (lock held)",
                                extra={"project_id": project_id, "job_id": job_id, "prompt_version": active_prompt_version})
                    return {
                        "project_id": project_id,
                        "job_id": job_id,
                        "status": "duplicate_ignored",
                        "detail": f"another worker is already executing project {project_id} revision {active_prompt_version}",
                    }
                held_locks.append((rev_lock_key, rev_lock_token))
                conflicting_running = (await db.execute(
                    select(Job).where(
                        Job.project_id == project_id,
                        Job.id != job_id,
                        Job.state == JobState.RUNNING.value,
                        Job.prompt_version == active_prompt_version,
                    ).limit(1)
                )).scalar_one_or_none()
                if conflicting_running is not None:
                    logger.info("Duplicate active revision job detected in DB",
                                extra={"project_id": project_id, "job_id": job_id, "active_job_id": conflicting_running.id})
                    return {
                        "project_id": project_id,
                        "job_id": job_id,
                        "status": "duplicate_ignored",
                        "detail": f"active job {conflicting_running.id} already running for revision {active_prompt_version}",
                    }
                prior_judgement = project.story_judgement if isinstance(project.story_judgement, dict) else {}
                prior_current_render_id = prior_judgement.get("current_render_id")
                clips = list((await db.execute(
                    select(Clip).where(Clip.project_id == project_id, Clip.status != ClipStatus.REJECTED.value)
                    .order_by(Clip.created_at)
                )).scalars())
                if not clips:
                    raise ValueError("this project has no usable clips")
                job.state = JobState.RUNNING.value
                job.stage = Stage.ANALYZING.value
                job.attempts = (job.attempts or 0) + 1
                job.started_at = datetime.now(timezone.utc)
                project.status = ProjectStatus.ANALYZING.value
                prompt = job.prompt_snapshot if job.prompt_snapshot is not None else (project.raw_prompt or "")
                user_id = project.user_id
                target_platform = job.target_platform_snapshot or project.target_platform
                edit_options = dict(job.edit_options_snapshot or project.edit_options or {})
                prompt_version = int(job.prompt_version or project.prompt_version or 1)
                analysis_clips = _select_auto_sources(clips, edit_options)
                excluded_exports = [c.id for c in clips if c not in analysis_clips]
                project.status_detail = f"analyzing {len(analysis_clips)} clips"
                sources = [ClipSource(clip_id=c.id, path=str(_storage_path(settings, c.storage_key)))
                           for c in analysis_clips]

                cached_context = None
                cache_reused = False
                try:
                    candidate = ContextPack.model_validate(project.context) if project.context else None
                    if candidate and {meta.clip_id for meta in candidate.video_metadata} == {c.id for c in analysis_clips}:
                        from orchestration.agents.intelligence.media import fingerprint_file
                        metadata = {meta.clip_id: meta for meta in candidate.video_metadata}
                        cache_reused = all(
                            metadata[c.id].fingerprint == fingerprint_file(str(_storage_path(settings, c.storage_key)))
                            for c in analysis_clips
                        )
                        if cache_reused:
                            cached_context = candidate
                except Exception as cache_error:
                    logger.info("clip-analysis cache invalidated", extra={"project_id": project_id,
                                                                          "reason": str(cache_error)[:240]})

                previous_success = (await db.execute(
                    select(Job).where(Job.project_id == project_id, Job.state == JobState.SUCCEEDED.value,
                                      Job.id != job_id)
                    .order_by(Job.prompt_version.desc(), Job.created_at.desc(), Job.id.desc()).limit(1)
                )).scalar_one_or_none()
                revision_mode = "initial"
                revision_base_job_id = None
                revision_base_intent = None
                if previous_success:
                    revision_base_job_id = previous_success.id
                    previous_prompt = previous_success.prompt_snapshot or ""
                    if previous_prompt == prompt:
                        revision_mode = "same_prompt"
                    elif is_incremental_revision(previous_prompt, prompt):
                        revision_mode = "incremental"
                        prior_result = previous_success.result if isinstance(previous_success.result, dict) else {}
                        prior_intent = prior_result.get("intent_snapshot")
                        if prior_intent:
                            try:
                                revision_base_intent = IntentAnalysis.model_validate(prior_intent)
                            except Exception as intent_error:
                                logger.warning("prior revision intent unavailable for merge: %s", intent_error)
                                revision_mode = "incremental_without_base"
                    else:
                        revision_mode = "replacement"
                reuse_story = None
                if previous_success and isinstance(previous_success.result, dict):
                    same_story_inputs = (
                        previous_success.prompt_snapshot == prompt
                        and previous_success.target_platform_snapshot == target_platform
                        and float((previous_success.edit_options_snapshot or {}).get("target_duration_s") or 0)
                        == float(edit_options.get("target_duration_s") or 0)
                        and (previous_success.edit_options_snapshot or {}).get("pace")
                        == edit_options.get("pace")
                    )
                    story_data = previous_success.result.get("story_plan_snapshot")
                    if same_story_inputs and story_data and cache_reused:
                        try:
                            reuse_story = StoryPlan.model_validate(story_data)
                        except Exception:
                            reuse_story = None
                await db.commit()

            from shared.task_persistence import TaskPersistence, TaskStage
            checkpoint_dir = settings.storage_root_path / "checkpoints" / project_id
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            persistence = TaskPersistence(str(checkpoint_dir))
            checkpoint = persistence.create(task_id=job_id, project_id=project_id)
            checkpoint.advance_to(TaskStage.ANALYZING)
            persistence.save(checkpoint)
            await _checkpoint_stage(
                TaskStage.ANALYZING.value,
                {
                    "prompt_version": prompt_version,
                    "clip_count": len(sources),
                    "resumed_from_stage": resumed_from_stage,
                },
            )

            publish(Stage.ANALYZING, f"Analyzing {len(sources)} clips", detail={"clips": len(sources)})

            pipeline = build_pipeline()
            crop_probe_failures: list[str] = []
            vision_reanalysis_ids: list[str] = []
            reused_clip_analysis_ids = set(cached_context.clip_intelligence) if cached_context else set()

            # Old ContextPacks predate stable active-picture detection. Refresh only
            # that inexpensive technical metadata while retaining fingerprint-valid
            # semantic analysis; a completed scan with no crop is cached explicitly.
            if cached_context:
                old_metadata = {meta.clip_id: meta for meta in cached_context.video_metadata}
                crop_sources = [source for source in sources
                                if not old_metadata[source.clip_id].content_crop_analyzed]
                if crop_sources:
                    refreshed, probe_failures = await pipeline.probe(crop_sources)
                    refreshed_by_id = {meta.clip_id: meta for meta in refreshed}
                    source_by_id = {source.clip_id: source for source in sources}
                    crop_probe_failures = [failure.clip_id for failure in probe_failures]
                    metadata = tuple(
                        refreshed_by_id.get(meta.clip_id, meta).model_copy(
                            update={"path": source_by_id[meta.clip_id].path}
                        ) for meta in cached_context.video_metadata
                    )
                    cached_context = cached_context.model_copy(update={"video_metadata": metadata})

            # A fingerprint proves the uploaded bytes are unchanged, but it cannot
            # make signal-only legacy analysis equivalent to newly available vision.
            # Re-analyze just those clips when the real local vision stack is ready.
            if (cached_context and pipeline.director.planner.vision_enabled
                    and not (edit_options.get("manual_timeline") and reuse_story)):
                duration_by_id = {meta.clip_id: meta.duration_s for meta in cached_context.video_metadata}
                vision_reanalysis_ids = [clip_id for clip_id, intelligence in cached_context.clip_intelligence.items()
                                         if hasattr(pipeline.team.vision, "describe_frame")
                                         and len(intelligence.frame_evidence) < math.ceil(0.75 * min(
                                             pipeline.team.max_frame_evidence,
                                             max(1, math.ceil(duration_by_id.get(
                                                 clip_id, intelligence.duration_s) /
                                                 pipeline.team.frame_evidence_interval_s))))]
                if vision_reanalysis_ids:
                    retained = {clip_id: intelligence for clip_id, intelligence
                                in cached_context.clip_intelligence.items()
                                if clip_id not in set(vision_reanalysis_ids)}
                    cached_context = cached_context.model_copy(update={"clip_intelligence": retained})
                    reuse_story = None
            reused_clip_analysis_ids = set(cached_context.clip_intelligence) if cached_context else set()
            cache_reused = bool(reused_clip_analysis_ids)

            analyzed = {"count": 0}
            total = len(sources)

            def on_event(event) -> None:
                """Director task events → real progress. Percent is clips finished / clips total."""
                from shared.contracts.director import TaskStatus

                if event.status != TaskStatus.SUCCEEDED:
                    return
                if event.task_id.startswith("analyze_clip:"):
                    analyzed["count"] += 1
                    publish(Stage.ANALYZING, f"Analyzed {analyzed['count']} of {total} clips",
                            percent=round(100 * analyzed["count"] / total, 1),
                            clip_id=event.task_id.split(":", 1)[1], detail={"analyzed": analyzed["count"], "total": total})
                elif event.task_id == "design_story":
                    checkpoint.advance_to(TaskStage.STORY_DESIGN)
                    persistence.save(checkpoint)
                    publish(Stage.STORY_BUILDING, "Building the story")

            pipeline.director.executor._on_event = on_event
            if (edit_options.get("manual_timeline") and cached_context and reuse_story
                    and previous_success and previous_success.prompt_snapshot == prompt
                    and previous_success.target_platform_snapshot == target_platform):
                publish(Stage.STORY_BUILDING, "Reusing analyzed footage for manual timeline edit")
                result = pipeline.manual_revision_from_cached(
                    cached_context, reuse_story, sources, target_platform, edit_options,
                )
                await pipeline.record_intent_decisions(result.intent, project_id=project_id)
            else:
                result = await pipeline.run(project_id=project_id, user_id=user_id, prompt=prompt, clips=sources,
                                            target_platform=target_platform, edit_options=edit_options,
                                            cached_context=cached_context, reuse_story_plan=reuse_story,
                                            revision_base_intent=revision_base_intent,
                                            manual_timeline_override=bool(edit_options.get("manual_timeline")),
                                            redesign_invalid_story=True)

            async with session_maker() as db:
                project = await db.get(Project, project_id)
                job = await db.get(Job, job_id)
                if (job is None or job.state != JobState.RUNNING.value or
                        (job.prompt_version is not None and int(job.prompt_version) != int(project.prompt_version or 1))):
                    return {"project_id": project_id, "job_id": job_id, "status": "stale",
                            "detail": "revision changed before pipeline results were persisted"}
                intent = result.intent.model_dump(mode="json")
                merge_note = next((note for note in result.intent.revisions
                                   if "targeted revision merged" in note), "")
                inherited_requirements = []
                if merge_note:
                    inherited_text = merge_note.partition("inherited unchanged requirements:")[2]
                    inherited_requirements = [item.strip() for item in inherited_text.split(",")
                                              if item.strip() and item.strip() != "none"]
                job.result = {
                    "prompt_version": prompt_version,
                    "revision_mode": revision_mode,
                    "revision_base_job_id": revision_base_job_id,
                    "inherited_requirements": inherited_requirements,
                    "intent_snapshot": intent,
                    "story_plan_snapshot": result.story.model_dump(mode="json") if result.story else None,
                    "input_sha256": {c.id: c.sha256 for c in clips},
                    "reused_clip_analysis": cache_reused,
                    "reused_clip_analysis_ids": sorted(reused_clip_analysis_ids),
                    "vision_reanalysis_ids": sorted(vision_reanalysis_ids),
                    "crop_probe_failures": crop_probe_failures,
                    "reused_story_plan": reuse_story is not None and not result.story_reuse_rejected,
                    "story_reuse_rejected_reason": result.story_reuse_rejected,
                }
                failures = [r.task_id for r in result.report.results if r.status.value == "failed"]
                if result.story is None:
                    # A failed revision must not replace the analysis and intent used
                    # by the last successful edit. Keep the attempted analysis on the
                    # failed job for diagnosis instead.
                    job.result = {**job.result, "attempted_context_snapshot":
                                  result.context_pack.model_dump(mode="json")}
                    project.status = ProjectStatus.FAILED.value
                    project.status_detail = f"story design did not complete: {result.report.reasoning}"
                    if job is not None:
                        job.state = JobState.FAILED.value
                        job.error = result.report.reasoning
                        job.finished_at = datetime.now(timezone.utc)
                    await db.commit()
                    publish(Stage.FAILED, project.status_detail, detail={"failed_tasks": failures})
                    return {"project_id": project_id, "status": "failed", "reason": result.report.reasoning}

                project.parsed_intent = intent
                project.context = result.context_pack.model_dump(mode="json")
                for clip_id, intelligence in result.context_pack.clip_intelligence.items():
                    clip = await db.get(Clip, clip_id)
                    if clip is None:
                        continue
                    clip.intelligence = intelligence.model_dump(mode="json")
                    clip.status = ClipStatus.ANALYZED.value
                    clip.scene_tags = list(intelligence.visual_tags) or None
                    clip.actions = list(intelligence.activities) or None
                    clip.quality_score = intelligence.quality_score
                    clip.quality_details = {"energy_score": intelligence.energy_score,
                                            "lighting": intelligence.lighting.value,
                                            "camera_motion": intelligence.camera_motion.value}
                    clip.emotion_tags = [intelligence.emotion.value] if intelligence.emotion else None

                story = result.story.model_dump(mode="json")
                judgement = await pipeline.judge_story(result.story, result.context_pack)
                project.story_plan = story
                project.story_judgement = {
                    **judgement.model_dump(mode="json"),
                    **({"current_render_id": prior_current_render_id} if prior_current_render_id else {}),
                }

                # Advance task checkpoint to timeline generation
                checkpoint.advance_to(TaskStage.TIMELINE_GENERATION)
                persistence.save(checkpoint)
                await _checkpoint_stage(
                    TaskStage.STORY_DESIGN.value,
                    {
                        "prompt_version": prompt_version,
                        "story_pattern": result.story.story_pattern,
                        "cuts": len(result.story.timeline),
                        "judge_score": judgement.overall_score,
                    },
                )
                await _checkpoint_stage(
                    TaskStage.TIMELINE_GENERATION.value,
                    {"prompt_version": prompt_version, "story_pattern": result.story.story_pattern},
                )

                # --- Layer 8, 9 & 10: Timeline Building & Audio Studio ---
                publish(Stage.TIMELINE_BUILDING, "Generating timeline and compiling execution plan")
                style_override = _style_override(edit_options)
                brief_constraints = _brief_render_constraints(
                    result.context_pack.intent.creative_brief, edit_options)
                style_override = {**brief_constraints["style"], **style_override}
                resolved_style = await run_style_stage(
                    context_pack=result.context_pack,
                    style_override=style_override,
                )
                selected_music = resolved_style.get("music")
                segment_crops = await pipeline.detect_segment_crops(result.story, result.context_pack)
                base_timeline = pipeline.generate_timeline_ir(result.story, result.context_pack,
                                                              style_override=style_override,
                                                              segment_crops=segment_crops)

                # Compose audio soundtrack with speech-aware ducking and hero accents
                audio_tracks = ()
                try:
                    publish(Stage.TIMELINE_BUILDING, "Composing background score and audio mixing")
                    if brief_constraints["add_music"]:
                        audio_tracks = await pipeline.build_soundtrack(
                            base_timeline, result.context_pack,
                            style=selected_music,
                        )
                except Exception as e:
                    logger.warning("Audio soundtrack composition skipped: %s", e)

                timeline_ir = pipeline.generate_timeline_ir(
                    result.story,
                    result.context_pack,
                    style_override=style_override,
                    audio_segments=audio_tracks if audio_tracks else None,
                )

                # --- Layer 12: Critic System & Bounded Revision Loop ---
                from orchestration.agents.critic.retry_logic import RetryManager

                retry_mgr = RetryManager()
                critic_verdict = None
                active_story = result.story
                best_story = active_story
                best_timeline_ir = timeline_ir
                best_score = 0.0
                best_verdict = None
                attempted_patterns = [active_story.story_pattern] if active_story.story_pattern else []

                try:
                    publish(Stage.TIMELINE_BUILDING, "Evaluating edit with Critic System")
                    critic_verdict = await run_critic_stage(
                        timeline=timeline_ir,
                        intent=result.context_pack.intent,
                        style_config=resolved_style,
                        story_plan=active_story,
                        retry_count=0,
                    )
                    best_score = float(critic_verdict.get("overall_score", 0.0))
                    best_verdict = critic_verdict
                    logger.info("Critic score (attempt 0): %.2f (should_retry=%s)", best_score, critic_verdict.get("should_retry"))

                    attempt = 0
                    while retry_mgr.should_retry(score=critic_verdict.get("overall_score", 0.0), retry_count=attempt):
                        attempt += 1
                        strategy = retry_mgr.get_retry_strategy(
                            feedback=critic_verdict.get("feedback", []),
                            scores=critic_verdict.get("scores", {}),
                        )
                        applied_focus = strategy.get("implemented_focus_areas", [])
                        deferred_focus = strategy.get("deferred_focus_areas", [])
                        if not applied_focus:
                            publish(
                                Stage.TIMELINE_BUILDING,
                                "Critic found no weak story or pacing dimension that this stage can revise",
                                detail={"attempt": attempt, "strategy": strategy},
                            )
                            break
                        focus_desc = ", ".join(applied_focus)
                        publish(
                            Stage.STORY_BUILDING,
                            f"Critic revision {attempt}/{RetryManager.MAX_RETRIES}: targeting {focus_desc}",
                            detail={"attempt": attempt, "strategy": strategy},
                        )
                        try:
                            revised_story, _ = await pipeline.redesign_story(
                                result.context_pack,
                                avoid_patterns=attempted_patterns,
                            )
                            if revised_story.story_pattern:
                                attempted_patterns.append(revised_story.story_pattern)
                            revised_crops = await pipeline.detect_segment_crops(
                                revised_story, result.context_pack,
                            )
                            revised_base = pipeline.generate_timeline_ir(
                                revised_story, result.context_pack, style_override=style_override,
                                segment_crops=revised_crops,
                            )
                            revised_audio = ()
                            if brief_constraints["add_music"]:
                                revised_audio = await pipeline.build_soundtrack(
                                    revised_base, result.context_pack,
                                    style=selected_music,
                                )
                            revised_timeline = pipeline.generate_timeline_ir(
                                revised_story,
                                result.context_pack,
                                style_override=style_override,
                                audio_segments=revised_audio if revised_audio else None,
                                segment_crops=revised_crops,
                            )
                            new_verdict = await run_critic_stage(
                                timeline=revised_timeline,
                                intent=result.context_pack.intent,
                                style_config=resolved_style,
                                story_plan=revised_story,
                                retry_count=attempt,
                            )
                            new_score = float(new_verdict.get("overall_score", 0.0))
                            logger.info("Critic revision attempt %d score: %.2f (vs previous best: %.2f)", attempt, new_score, best_score)

                            # Keep the best valid result if a revision worsens quality
                            if new_score > best_score:
                                best_score = new_score
                                best_story = revised_story
                                best_timeline_ir = revised_timeline
                                best_verdict = new_verdict

                            critic_verdict = new_verdict
                        except Exception as rev_err:
                            logger.warning("Critic revision attempt %d failed: %s", attempt, rev_err)
                            break

                    # Preserve the best evaluated edit result across all bounded retry attempts
                    active_story = best_story
                    timeline_ir = best_timeline_ir
                    critic_verdict = best_verdict or critic_verdict
                    logger.info("Selected final edit with score: %.2f (pattern=%s)", best_score, active_story.story_pattern)
                except Exception as critic_err:
                    logger.warning("Critic evaluation skipped: %s", critic_err)

                manual_edit = None
                if edit_options.get("manual_timeline"):
                    from services.timeline_generator.manual import ManualTimeline, apply_manual_timeline
                    metadata = {item.clip_id: item for item in result.context_pack.video_metadata}
                    manual_edit = ManualTimeline.model_validate(edit_options["manual_timeline"])
                    window_crops = {}
                    for index, shot in enumerate(manual_edit.shots):
                        meta = metadata.get(shot.clip_id)
                        if meta is not None:
                            window_crops[index] = meta.content_crop or await pipeline.media.detect_content_crop_for_window(
                                meta, shot.source_in_ms / 1000, shot.source_out_ms / 1000,
                            )
                    timeline_ir = apply_manual_timeline(
                        timeline_ir,
                        manual_edit,
                        {clip_id: round(item.duration_s * 1000) for clip_id, item in metadata.items()},
                        {clip_id: (item.path, item.has_audio, item.content_crop)
                         for clip_id, item in metadata.items()},
                        window_crops=window_crops,
                    )

                render_dir = settings.storage_root_path / "renders" / project_id
                render_dir.mkdir(parents=True, exist_ok=True)
                render_brief = _refresh_prompt_text_styles(result.context_pack.intent.creative_brief, prompt)
                if manual_edit is not None and manual_edit.titles is not None:
                    from services.timeline_generator.manual import apply_manual_title_overrides
                    render_brief = apply_manual_title_overrides(
                        render_brief, manual_edit.titles, timeline_ir.render_duration_s)
                overlays, grain_strength, unavailable_effects = _materialize_prompt_visuals(
                    render_brief,
                    timeline_ir.total_duration_ms,
                    render_dir,
                    job_id,
                    timeline_ir.width,
                    timeline_ir.height,
                    title_position=(None if manual_edit is not None and manual_edit.titles is not None
                                    else edit_options.get("title_position")),
                    manual_positions=manual_edit is not None and manual_edit.titles is not None,
                )
                timeline_ir = revalidate(
                    timeline_ir,
                    text_overlays=overlays,
                    grain_strength=grain_strength,
                )

                # Transcribe original sources before rendering, once per unique
                # source. The cache keeps source-relative timestamps stable across
                # revisions; a missing model never triggers an implicit download.
                manual_captions = (edit_options.get("manual_timeline") or {}).get("captions")
                caption_style = edit_options.get("caption_style")
                if caption_style is None:
                    if brief_constraints["captions_off"]:
                        caption_style = "None"
                    else:
                        inferred_caption = result.context_pack.intent.caption_style
                        caption_style = inferred_caption.value.value if inferred_caption and inferred_caption.value else "None"
                if manual_captions and caption_style == "None":
                    raise ValueError("Manual captions require a caption style; select one in Revise edit")
                speech_alignment = {"status": "unavailable", "reason": "No source-level transcript was available."}
                manual_speech_align = bool((edit_options.get("manual_timeline") or {}).get("speech_align"))
                if (not edit_options.get("manual_timeline") or manual_speech_align
                        or (caption_style != "None" and manual_captions is None)):
                    from speech.transcriber import LocalWhisperModelUnavailable, WhisperTranscriber

                    transcriber = WhisperTranscriber(model_size=settings.WHISPER_MODEL_SIZE,
                                                     ffmpeg_bin=settings.FFMPEG_PATH)
                    try:
                        transcriber.available_model_path()
                    except LocalWhisperModelUnavailable as exc:
                        speech_alignment = {"status": "blocked", "reason": str(exc)}
                        if caption_style != "None":
                            raise RuntimeError(f"Captions need a local Whisper checkpoint: {exc}") from exc
                    else:
                        from speech.pacing import align_timeline_to_speech
                        from services.edit_executor.validator import EditPlanValidator

                        transcripts = {}
                        provenance = []
                        for segment in timeline_ir.video_segments:
                            if segment.has_audio and segment.source_path not in transcripts:
                                publish(Stage.TIMELINE_BUILDING,
                                        f"Transcribing source audio for {segment.clip_id} locally")
                                transcript = await transcriber.transcribe_video_cached(
                                    segment.source_path,
                                    settings.storage_root_path / "transcripts" / project_id,
                                )
                                transcripts[segment.source_path] = transcript
                                provenance.append(transcript["provenance"])
                        source_durations = {item.clip_id: round(item.duration_s * 1000)
                                            for item in result.context_pack.video_metadata}
                        speech_plan = align_timeline_to_speech(
                            timeline_ir, transcripts, source_durations,
                            preserve_cuts=bool(edit_options.get("manual_timeline")) and not manual_speech_align,
                        )
                        EditPlanValidator().validate(
                            speech_plan.timeline, source_durations_ms=source_durations,
                        ).raise_if_invalid()
                        timeline_ir = speech_plan.timeline
                        speech_alignment = {"status": speech_plan.status,
                                            "decisions": list(speech_plan.decisions),
                                            "provenance": provenance,
                                            "caption_count": len(timeline_ir.caption_cues),
                                            "reason": "Transcript-backed boundary proposal; speech accuracy needs human review."
                                            if transcripts else "No audio source was available for transcription."}
                elif edit_options.get("manual_timeline"):
                    speech_alignment = {"status": "user_override", "reason":
                                        "Manual cuts and any manual captions were retained; speech alignment was not inferred."}

                existing_timeline = (await db.execute(
                    select(Timeline).where(Timeline.project_id == project_id)
                )).scalar_one_or_none()
                if existing_timeline and existing_timeline.entries:
                    previous_entries = existing_timeline.entries
                    previous_quality = (existing_timeline.style_config or {}).get("render_quality") or {}
                    audio_passed = any(item.get("name") == "audio_clipping" and item.get("status") == "passed"
                                       for item in previous_quality.get("checks", ()))
                    previous_limit = previous_entries.get("audio_peak_limit")
                    previous_paths = {segment["source_path"] for segment in previous_entries.get("video_segments", ())}
                    current_paths = {segment.source_path for segment in timeline_ir.video_segments}
                    if audio_passed and previous_limit is not None and current_paths == previous_paths:
                        timeline_ir = revalidate(timeline_ir, audio_peak_limit=previous_limit)
                timeline_row = existing_timeline or Timeline(id=f"timeline_{job_id}", project_id=project_id)
                timeline_row.story_acts = {"assignments": active_story.act_assignments, "hero_clip_id": active_story.hero_clip_id}
                timeline_row.style_config = {
                    "job_id": job_id,
                    "prompt_version": job.prompt_version if job is not None else project.prompt_version,
                    "edit_options": dict(edit_options),
                    "pace": active_story.pace.value.value,
                    "story_validation": {
                        "passed": active_story.validation.passed,
                        "violations": [item.model_dump(mode="json")
                                       for item in active_story.validation.violations],
                    },
                    "emotion": active_story.emotion.value.value,
                    "creative_brief": render_brief.model_dump(mode="json"),
                    "rendered_text_overlays": [overlay.model_dump(mode="json") for overlay in overlays],
                    "grain_strength": grain_strength,
                    "manual_timeline_applied": bool(edit_options.get("manual_timeline")),
                    "excluded_prior_exports": excluded_exports,
                    "shot_decisions": [
                        {"clip_id": segment.clip_id,
                         "reason": (active_story.timeline[index].reasoning
                                    if index < len(active_story.timeline)
                                    and active_story.timeline[index].clip_id == segment.clip_id
                                    else "AI-selected timeline segment; no matching story-cut explanation was saved."),
                         "origin": "ai_inference",
                         "frame_evidence": _frame_evidence_for_segment(
                             result.context_pack.clip_intelligence.get(segment.clip_id), segment)}
                        for index, segment in enumerate(timeline_ir.video_segments)
                    ] if not edit_options.get("manual_timeline") else [
                        {"clip_id": segment.clip_id, "reason": "User selected or adjusted this shot.",
                         "origin": "user_override",
                         "frame_evidence": _frame_evidence_for_segment(
                             result.context_pack.clip_intelligence.get(segment.clip_id), segment)}
                        for segment in timeline_ir.video_segments
                    ],
                    "unsupported_effects": unavailable_effects,
                    "speech_alignment": speech_alignment,
                    "timeline_validation": {
                        "is_valid": bool(edit_options.get("manual_timeline")) or bool(
                            result.validation and result.validation.passed),
                        "errors": [] if edit_options.get("manual_timeline") else [
                            violation.message for violation in (result.validation.violations if result.validation else ())
                            if violation.severity == "error"
                        ],
                        "warnings": [
                            violation.message for violation in (result.validation.violations if result.validation else ())
                            if violation.severity != "error"
                        ],
                    },
                    "critic_evaluation": critic_verdict,
                }
                timeline_row.entries = timeline_ir.model_dump(mode="json")
                timeline_row.total_duration = timeline_ir.duration_s
                if existing_timeline is None:
                    db.add(timeline_row)

                # A real timeline is now persisted even if the later FFmpeg step
                # fails, so an operator can identify the failed layer.
                project.status = ProjectStatus.RENDERING.value
                project.status_detail = "timeline validated; preparing FFmpeg render"
                if job is not None:
                    job.stage = Stage.TIMELINE_BUILDING.value
                await db.commit()

                if (not edit_options.get("manual_timeline")
                        and (result.validation is None or not result.validation.passed)):
                    errors = timeline_row.style_config["timeline_validation"]["errors"]
                    raise RuntimeError(
                        "Automatic story plan failed validation. Inspect the saved timeline and adjust it before "
                        "rendering: " + "; ".join(errors or ["validator returned no passing report"]))

                # --- Layer 13: Media Rendering ---
                checkpoint.advance_to(TaskStage.RENDERING)
                persistence.save(checkpoint)
                await _checkpoint_stage(
                    TaskStage.RENDERING.value,
                    {"prompt_version": prompt_version, "duration_s": timeline_ir.duration_s},
                )
                publish(Stage.RENDERING, "Rendering final media output with FFmpeg")
                
                render_file = render_dir / f"final_{job_id}.mp4"

                def on_render_progress(pct: float, elapsed: float, stage_name: str):
                    publish(Stage.RENDERING, f"Rendering video: {pct:.0f}%", percent=pct, detail={"stage": stage_name, "elapsed_s": elapsed})

                render_result = await pipeline.render_story(
                    story=active_story,
                    pack=result.context_pack,
                    output_path=str(render_file),
                    on_progress=on_render_progress,
                    timeline=timeline_ir,
                )

                if not render_result.success:
                    checkpoint.mark_failed(render_result.error_message or "Rendering failed")
                    persistence.save(checkpoint)
                    await _checkpoint_stage(
                        TaskStage.FAILED.value,
                        {"error": render_result.error_message or "Rendering failed"},
                    )
                    raise RuntimeError(f"Rendering failed: {render_result.error_message}")

                if not render_result.validation_passed:
                    raise RuntimeError("FFprobe did not validate the rendered MP4.")

                if manual_captions is not None or (caption_style and caption_style != "None"):
                    timeline_row.style_config = {
                        **(timeline_row.style_config or {}),
                        "caption_state": "requested",
                    }
                    await db.commit()
                    publish(Stage.RENDERING, "Burning edited captions" if manual_captions is not None
                            else "Transcribing speech and burning captions with local Whisper")
                    try:
                        from services.edit_executor.caption_engine import CaptionEngine
                        from services.render_farm.output_validator import OutputValidator

                        caption_engine = CaptionEngine(
                            model_size=settings.WHISPER_MODEL_SIZE,
                            ffmpeg_bin=settings.FFMPEG_PATH,
                            temp_dir=str(render_dir),
                        )
                        captions = [
                            {"start": cue.start_ms / 1000, "end": cue.end_ms / 1000,
                             "text": cue.text}
                            for cue in timeline_ir.caption_cues
                        ]
                        timeline_row.style_config = {
                            **(timeline_row.style_config or {}),
                            "caption_segments": [
                                {"start": segment["start"], "end": segment["end"], "text": segment["text"]}
                                for segment in captions
                            ],
                            "caption_state": ("user_edited" if captions else "user_removed")
                            if manual_captions is not None else (
                                "transcribed" if captions else "no_complete_source_caption_cues"),
                        }
                        if captions:
                            caption_file = render_dir / f"captioned_{job_id}.mp4"
                            await caption_engine.burn_captions(
                                str(render_file), captions, str(caption_file), style=caption_style,
                                width=render_result.width, height=render_result.height,
                                avoid_overlays=timeline_ir.text_overlays,
                            )
                            caption_validation = await OutputValidator(
                                ffprobe_bin=settings.FFPROBE_PATH,
                            ).validate(
                                caption_file, timeline_ir, render_result.render_time_s,
                                render_result.encoder_used,
                            )
                            if not caption_validation.success or not caption_validation.validation_passed:
                                raise RuntimeError(caption_validation.error_message or "captioned video failed validation")
                            render_file = caption_file
                            render_result = caption_validation
                    except Exception as caption_error:
                        timeline_row.style_config = {
                            **(timeline_row.style_config or {}),
                            "caption_state": "failed",
                            "caption_error": str(caption_error)[:500],
                        }
                        await db.commit()
                        raise RuntimeError(
                            "Captions were requested but local transcription or caption rendering failed. "
                            f"Check the Whisper installation/model ({settings.WHISPER_MODEL_SIZE}): {caption_error}"
                        ) from caption_error

                # Inspect encoded pixels and audio before publishing any render.
                # A failed requirement leaves the prior successful version current.
                from services.render_farm.render_critic import inspect_render

                render_quality = await inspect_render(
                    str(render_file), timeline_ir, ffmpeg_bin=settings.FFMPEG_PATH,
                    storage_root=str(settings.storage_root_path),
                    actual_duration_s=render_result.duration_s,
                    scene_beats=render_brief.scene_beats,
                    captions_burned=render_file.name.startswith("captioned_"),
                )
                failed_checks = {item["name"] for item in render_quality["checks"]
                                 if item["status"] == "failed"}
                if (failed_checks == {"audio_clipping"}
                        and timeline_ir.audio_peak_limit is None):
                    from shared.contracts.base import revalidate
                    from services.edit_executor.validator import EditPlanValidator

                    repaired_timeline = revalidate(timeline_ir, audio_peak_limit=0.6)
                    source_durations_ms = {meta.clip_id: round(meta.duration_s * 1000)
                                           for meta in result.context_pack.video_metadata}
                    EditPlanValidator().validate(
                        repaired_timeline, source_durations_ms=source_durations_ms).raise_if_invalid()
                    repaired_file = render_dir / f"repaired_audio_{job_id}.mp4"
                    publish(Stage.RENDERING, "Decoded samples confirmed clipping; rendering one limited-audio revision")
                    repaired_result = await pipeline.render_story(
                        story=active_story, pack=result.context_pack,
                        output_path=str(repaired_file), on_progress=on_render_progress,
                        timeline=repaired_timeline,
                    )
                    if repaired_result.success and repaired_result.validation_passed:
                        checked_file = repaired_file
                        checked_result = repaired_result
                        repaired_captions = render_file.name.startswith("captioned_")
                        if repaired_captions:
                            from services.render_farm.output_validator import OutputValidator

                            checked_file = render_dir / f"repaired_captioned_{job_id}.mp4"
                            await caption_engine.burn_captions(
                                str(repaired_file), captions, str(checked_file), style=caption_style,
                                width=repaired_result.width, height=repaired_result.height,
                                avoid_overlays=repaired_timeline.text_overlays,
                            )
                            checked_result = await OutputValidator(
                                ffprobe_bin=settings.FFPROBE_PATH,
                            ).validate(checked_file, repaired_timeline, repaired_result.render_time_s,
                                       repaired_result.encoder_used)
                            if not checked_result.success or not checked_result.validation_passed:
                                raise RuntimeError(checked_result.error_message or
                                                   "repaired captioned video failed validation")
                        repaired_quality = await inspect_render(
                            str(checked_file), repaired_timeline, ffmpeg_bin=settings.FFMPEG_PATH,
                            storage_root=str(settings.storage_root_path),
                            actual_duration_s=checked_result.duration_s,
                            scene_beats=render_brief.scene_beats,
                            captions_burned=repaired_captions,
                        )
                        repaired_quality["repair_attempt"] = {
                            "cause": "audio_clipping", "timeline_change": "audio_peak_limit=0.6",
                            "previous_output_path": str(render_file),
                            "previous_check": next(item for item in render_quality["checks"]
                                                   if item["name"] == "audio_clipping"),
                        }
                        render_quality = repaired_quality
                        if not any(item["status"] == "failed" for item in repaired_quality["checks"]):
                            render_file = checked_file
                            render_result = checked_result
                            timeline_ir = repaired_timeline
                            timeline_row.entries = repaired_timeline.model_dump(mode="json")
                    else:
                        render_quality["repair_attempt"] = {
                            "cause": "audio_clipping", "timeline_change": "audio_peak_limit=0.6",
                            "error": repaired_result.error_message or "repaired render did not validate",
                        }
                from services.render_farm.targeted_repair import attempt_black_ending_repair

                async def render_ending_candidate(candidate, path):
                    publish(Stage.RENDERING, "Source ending fades to black; shifting the final source window earlier")
                    return await pipeline.render_story(
                        story=active_story, pack=result.context_pack,
                        output_path=str(path), on_progress=on_render_progress, timeline=candidate,
                    )

                async def inspect_ending_candidate(candidate, path, encoded):
                    return await inspect_render(
                        str(path), candidate, ffmpeg_bin=settings.FFMPEG_PATH,
                        storage_root=str(settings.storage_root_path),
                        actual_duration_s=encoded.duration_s, scene_beats=render_brief.scene_beats,
                    )

                ending_outcome = await attempt_black_ending_repair(
                    timeline_ir, render_quality, render_file, render_result,
                    render_dir / f"repaired_ending_{job_id}.mp4",
                    {meta.clip_id: round(meta.duration_s * 1000)
                     for meta in result.context_pack.video_metadata},
                    render_ending_candidate, inspect_ending_candidate,
                    manual_override=bool(edit_options.get("manual_timeline")) or
                                    render_file.name.startswith("captioned_"),
                )
                render_quality = ending_outcome.report
                if ending_outcome.accepted:
                    render_file = ending_outcome.output_path
                    render_result = ending_outcome.result
                    timeline_ir = ending_outcome.timeline
                    timeline_row.entries = timeline_ir.model_dump(mode="json")
                from services.render_farm.brief_validator import validate_brief_output
                brief_validation = validate_brief_output(
                    render_brief, timeline_ir, render_quality,
                    requested_duration_s=active_story.requested_duration_s,
                    captions_burned=render_file.name.startswith("captioned_"),
                )
                timeline_row.style_config = {
                    **(timeline_row.style_config or {}), "render_quality": render_quality,
                    "brief_validation": brief_validation,
                }
                await db.commit()
                if render_quality["status"] == "failed":
                    names = ", ".join(item["name"] for item in render_quality["checks"]
                                      if item["status"] == "failed")
                    raise RuntimeError(f"Rendered MP4 failed visual verification: {names}")
                if brief_validation["status"] == "failed":
                    names = ", ".join(item["name"] for item in brief_validation["checks"]
                                      if item["status"] == "failed")
                    raise RuntimeError(f"Rendered MP4 failed explicit brief requirements: {names}")

                # --- Layer 6 & 13: Platform Export ---
                checkpoint.advance_to(TaskStage.EXPORTING)
                persistence.save(checkpoint)
                await _checkpoint_stage(
                    TaskStage.EXPORTING.value,
                    {"prompt_version": prompt_version, "master_mp4": str(render_file)},
                )
                platform_export_path = None
                target_platform = result.context_pack.platform.platform.value if result.context_pack.platform else "general"
                if target_platform in ("tiktok", "instagram", "youtube_short", "twitter"):
                    try:
                        from services.render_farm.format_exporter import FormatExporter
                        from services.render_farm.output_validator import OutputValidator
                        publish(Stage.RENDERING, f"Exporting optimized {target_platform} format")
                        export_file = render_dir / f"export_{target_platform}_{job_id}.mp4"
                        exporter = FormatExporter()
                        platform_export_path = await exporter.export_for_platform(
                            input_path=str(render_file),
                            output_path=str(export_file),
                            platform=target_platform,
                            resolution="1080p",
                        )
                        export_validation = await OutputValidator(ffprobe_bin=settings.FFPROBE_PATH).validate(
                            platform_export_path, timeline_ir, render_result.render_time_s, render_result.encoder_used,
                        )
                        if not export_validation.success or not export_validation.validation_passed:
                            raise RuntimeError(export_validation.error_message or "platform export failed validation")
                    except Exception as exp_err:
                        logger.warning("Platform export failed validation: %s", exp_err)
                        raise RuntimeError(f"The {target_platform} export could not be validated: {exp_err}") from exp_err

                # Re-read durable state after the long FFmpeg phase. A cancelled or
                # superseded task may leave an unreferenced file, but can never publish
                # it as the project's current result.
                await db.refresh(job)
                await db.refresh(project)
                if (job.state != JobState.RUNNING.value or
                        (job.prompt_version is not None and int(job.prompt_version) != int(project.prompt_version or 1))):
                    return {"project_id": project_id, "job_id": job_id, "status": "stale",
                            "detail": "job was cancelled or superseded before render commit"}

                checkpoint.mark_complete(artifacts={
                    "master_mp4": str(render_file),
                    "platform_export": platform_export_path,
                    "critic_score": critic_verdict.get("overall_score") if critic_verdict else None,
                })
                persistence.save(checkpoint)
                await _checkpoint_stage(
                    TaskStage.COMPLETE.value,
                    {
                        "prompt_version": prompt_version,
                        "master_mp4": str(render_file),
                        "platform_export": platform_export_path,
                        "critic_score": critic_verdict.get("overall_score") if critic_verdict else None,
                    },
                )

                timeline_row.style_config = {
                    **(timeline_row.style_config or {}),
                    "compiled_execution_plan": render_result.execution_plan,
                    "platform_export": platform_export_path,
                    "render_metadata": {
                        "output_path": render_result.output_path,
                        "duration_s": render_result.duration_s,
                        "width": render_result.width,
                        "height": render_result.height,
                        "fps": render_result.fps,
                        "video_codec": render_result.video_codec,
                        "audio_codec": render_result.audio_codec,
                        "audio_duration_s": render_result.audio_duration_s,
                        "encoder": render_result.encoder_used,
                        "file_size_bytes": render_result.file_size_bytes,
                        "validation_passed": render_result.validation_passed,
                        "warnings": list(render_result.warnings),
                    },
                }

                # Persist Render rows
                from app.models.render import Render, RenderStatus
                from uuid import uuid4

                render_id = str(uuid4())
                render_row = Render(
                    id=render_id,
                    project_id=project_id,
                    job_id=job_id,
                    status=RenderStatus.COMPLETE.value,
                    resolution=f"{render_result.width}x{render_result.height}",
                    format="mp4",
                    output_path=str(render_file),
                    file_size_bytes=float(render_result.file_size_bytes),
                    duration=float(render_result.duration_s),
                    progress_percent=100.0,
                    started_at=job.started_at if job else None,
                    completed_at=datetime.now(timezone.utc),
                    created_at=datetime.now(timezone.utc),
                )
                db.add(render_row)

                # Compare critic scores only when every score input is identical.
                # A changed prompt or option set has no comparable baseline.
                from app.models.render import RenderStatus
                from app.services.storage_paths import resolve_stored_mp4

                prior_render = await db.get(Render, prior_current_render_id) if prior_current_render_id else None
                if prior_render is None and previous_success and isinstance(previous_success.result, dict):
                    previous_render_id = previous_success.result.get("render_id")
                    prior_render = await db.get(Render, previous_render_id) if previous_render_id else None
                prior_job = await db.get(Job, prior_render.job_id) if prior_render and prior_render.job_id else None
                prior_result = prior_job.result if prior_job and isinstance(prior_job.result, dict) else {}
                prior_critic_score = prior_result.get("critic_score")
                current_critic_score = critic_verdict.get("overall_score") if critic_verdict else None
                current_sha = {clip.id: clip.sha256 for clip in clips}
                prior_sha = prior_result.get("input_sha256")
                same_evaluation_inputs = bool(
                    prior_job and prior_sha == current_sha
                    and prior_job.prompt_snapshot == prompt
                    and prior_job.target_platform_snapshot == target_platform
                    and (prior_job.edit_options_snapshot or {}) == edit_options
                )
                prior_render_accessible = False
                if prior_render and prior_render.status == RenderStatus.COMPLETE.value and prior_render.output_path:
                    try:
                        prior_path = resolve_stored_mp4(prior_render.output_path, settings.storage_root_path)
                        prior_render_accessible = prior_path.is_file() and prior_path.stat().st_size >= 1024
                    except (OSError, ValueError):
                        prior_render_accessible = False
                score_worse = bool(
                    same_evaluation_inputs and prior_render_accessible
                    and isinstance(prior_critic_score, (int, float))
                    and isinstance(current_critic_score, (int, float))
                    and float(current_critic_score) < float(prior_critic_score)
                )
                needs_review = (render_quality.get("status") != "passed" or
                                brief_validation.get("status") != "passed")
                retain_prior_render = score_worse or needs_review
                chosen_current_render_id = (prior_render.id if prior_render_accessible and retain_prior_render
                                            else None if needs_review else render_id)

                if platform_export_path and os.path.exists(platform_export_path):
                    export_render_id = str(uuid4())
                    export_size = os.path.getsize(platform_export_path)
                    export_row = Render(
                        id=export_render_id,
                        project_id=project_id,
                        job_id=job_id,
                        status=RenderStatus.COMPLETE.value,
                        resolution="1080x1920" if target_platform in ("tiktok", "instagram", "youtube_short") else f"{render_result.width}x{render_result.height}",
                        format="mp4",
                        platform=target_platform,
                        output_path=platform_export_path,
                        file_size_bytes=float(export_size),
                        duration=float(render_result.duration_s),
                        progress_percent=100.0,
                        started_at=job.started_at if job else None,
                        completed_at=datetime.now(timezone.utc),
                        created_at=datetime.now(timezone.utc),
                    )
                    db.add(export_row)

                project.status = ProjectStatus.COMPLETE.value
                project.status_detail = (f"video ready: {render_result.duration_s:.1f}s, "
                                         f"{render_result.width}x{render_result.height}, {render_result.file_size_mb}MB")
                requested_duration_s = active_story.requested_duration_s
                duration_notice = _duration_limit_notice(
                    requested_duration_s,
                    timeline_ir.duration_s,
                    render_result.duration_s,
                    result.context_pack.platform.max_duration_s if result.context_pack.platform else None,
                )
                if duration_notice:
                    project.status_detail += f" · {duration_notice}"
                if score_worse and not needs_review:
                    project.status_detail += (
                        f" · Previous render retained: critic score {float(current_critic_score):.2f} "
                        f"was below {float(prior_critic_score):.2f} for the same prompt and options."
                    )
                if needs_review:
                    project.status_detail += " · Candidate needs review before promotion."
                project.story_judgement = {
                    **(project.story_judgement or {}),
                    "current_render_id": chosen_current_render_id,
                    "promotion_pending_render_id": render_id if needs_review else None,
                }
                if not render_file.is_file() or render_file.stat().st_size < 1024:
                    raise RuntimeError("The validated MP4 disappeared or became inaccessible before completion.")
                if job is not None:
                    job.state = JobState.SUCCEEDED.value
                    job.stage = Stage.COMPLETE.value
                    job.finished_at = datetime.now(timezone.utc)
                    job.result = {**(job.result or {}),
                                  "story_pattern": active_story.story_pattern,
                                  "cuts": len(active_story.timeline),
                                  "duration_s": render_result.duration_s,
                                  "audio_duration_s": render_result.audio_duration_s,
                                  "requested_duration_s": requested_duration_s,
                                  "planned_duration_s": timeline_ir.duration_s,
                                  "expected_render_duration_s": timeline_ir.render_duration_s,
                                  "duration_tolerance_s": (max(DURATION_TOLERANCE_ABS_S,
                                                                requested_duration_s * DURATION_TOLERANCE_RELATIVE)
                                                            if requested_duration_s is not None else None),
                                  "duration_limited": duration_notice is not None,
                                  "duration_notice": duration_notice,
                                  "transition_overlap_s": timeline_ir.duration_s - timeline_ir.render_duration_s,
                                  "render_id": render_id,
                                  "output_path": str(render_file),
                                  "platform_export": platform_export_path,
                                  "judge_score": judgement.overall_score,
                                  "critic_score": critic_verdict.get("overall_score") if critic_verdict else None,
                                  "previous_critic_score": prior_critic_score if same_evaluation_inputs else None,
                                  "render_promoted": chosen_current_render_id == render_id,
                                  "retained_render_id": (prior_render.id if prior_render_accessible and
                                                         chosen_current_render_id == prior_render.id else None),
                                  "render_quality_status": render_quality.get("status"),
                                  "brief_validation_status": brief_validation.get("status"),
                                  "reused_clip_analysis": cache_reused,
                                  "reused_clip_analysis_ids": sorted(reused_clip_analysis_ids),
                                  "vision_reanalysis_ids": sorted(vision_reanalysis_ids),
                                  "crop_probe_failures": crop_probe_failures,
                                  "reused_story_plan": reuse_story is not None,
                                  "degraded_tasks": failures,
                                  "artifacts": {
                                      "context_pack": "projects.context",
                                      "story_plan": "projects.story_plan",
                                      "timeline_ir": "timelines.entries",
                                      "compiled_execution_plan": "timelines.style_config.compiled_execution_plan",
                                      "render_metadata": "timelines.style_config.render_metadata",
                                      "final_mp4": str(render_file),
                                      "platform_export": platform_export_path,
                                  }}
                await db.commit()

            publish(Stage.COMPLETE, project.status_detail,
                    percent=100.0,
                    detail={"story_pattern": active_story.story_pattern, "cuts": len(active_story.timeline),
                                  "duration_s": render_result.duration_s, "render_id": render_id,
                                  "output_path": str(render_file), "judge_score": judgement.overall_score,
                                  "critic_score": critic_verdict.get("overall_score") if critic_verdict else None,
                                  "platform_export": platform_export_path,
                                  "validation_passed": active_story.validation.passed})
            logger.info("pipeline complete with rendered video", extra={"project_id": project_id, "job_id": job_id,
                                                                        "output_path": str(render_file)})
            return {"project_id": project_id, "status": "complete", "story_pattern": active_story.story_pattern,
                    "cuts": len(active_story.timeline), "render_id": render_id, "output_path": str(render_file),
                    "platform_export": platform_export_path, "duration_s": render_result.duration_s,
                    "judge_score": judgement.overall_score,
                    "critic_score": critic_verdict.get("overall_score") if critic_verdict else None}
    finally:
        for lock_key, lock_token in reversed(held_locks):
            try:
                await idempotency_guard.release(lock_key, lock_token)
            except Exception:
                pass
        await idempotency_guard.close()
        await redis_checkpoints.close()
        await engine.dispose()



def _storage_path(settings, storage_key: str):
    """Absolute path for a clip's storage key.

    Uses ``settings.storage_root_path``, which anchors a relative ``STORAGE_ROOT`` to the
    repository root. Resolving it against the worker's cwd instead would make the worker look
    in a different directory from the one the API wrote to.
    """
    return (settings.storage_root_path / storage_key).resolve()


def _style_override(options: dict) -> dict:
    """Make explicit visual choices outrank learned or inferred style preferences."""
    override = {}
    if options.get("color_grade"):
        override["color_grade"] = options["color_grade"]
    if options.get("caption_style") and options["caption_style"] != "None":
        override["captions"] = options["caption_style"]
    if options.get("music_style"):
        override["music"] = options["music_style"]
    if options.get("aspect_ratio"):
        override["aspect_ratio"] = options["aspect_ratio"]
    if options.get("style_preset"):
        override["style_preset"] = options["style_preset"]
    if options.get("pace"):
        override["pace"] = options["pace"]
    if options.get("transition"):
        override["transitions"] = options["transition"]
    if options.get("transition_duration_ms") is not None:
        override["transition_ms"] = options["transition_duration_ms"]
    if options.get("scale_mode"):
        override["scale_mode"] = options["scale_mode"]
    for field in ("brightness", "contrast", "saturation", "gamma", "shadow_coolness", "highlight_warmth", "vignette"):
        if options.get(field) is not None:
            override[field] = options[field]
    return override


def _brief_render_constraints(brief, options: dict) -> dict:
    """Apply explicit prompt requirements unless a concrete user setting overrides them."""
    required = {(item.category, item.value) for item in brief.directives
                if item.priority == "required"}
    style = {}
    if ("color", "natural") in required:
        style.update(color_grade="natural", brightness=0.0, contrast=1.0,
                     saturation=1.0, gamma=1.0, shadow_coolness=0.0,
                     highlight_warmth=0.0, vignette=0.0)
        if options.get("color_grade") not in (None, "natural"):
            raise ValueError("Brief requires natural color, but the explicit color_grade setting conflicts")
    if ("transition", "cut") in required:
        style["transitions"] = "cut"
        if options.get("transition") not in (None, "cut"):
            raise ValueError("Brief requires cuts, but the explicit transition setting conflicts")
    music_off = ("audio", "music_off") in required
    music_on = ("audio", "music_on") in required
    captions_off = ("text", "captions_off") in required
    if music_off and music_on:
        raise ValueError("Brief both requires and forbids generated music")
    if music_off and options.get("add_music") is True:
        raise ValueError("Brief forbids music, but the explicit add_music setting enables it")
    if music_on and options.get("add_music") is False:
        raise ValueError("Brief requires music, but the explicit add_music setting disables it")
    if music_off and options.get("music_style"):
        raise ValueError("Brief forbids music, but the explicit music_style setting selects it")
    if captions_off and options.get("caption_style") not in (None, "None"):
        raise ValueError("Brief forbids captions, but the explicit caption_style setting enables them")
    if captions_off and (options.get("manual_timeline") or {}).get("captions"):
        raise ValueError("Brief forbids captions, but manual caption cues were supplied")
    required_title_positions = {item.position for item in brief.text_overlays
                                if item.role == "title" and item.position is not None}
    if options.get("title_position") and required_title_positions and options["title_position"] not in required_title_positions:
        raise ValueError("Brief requires a title position that conflicts with the explicit title_position setting")
    add_music = music_on or options.get("add_music") is True or bool(options.get("music_style"))
    return {"style": style, "add_music": not music_off and add_music,
            "captions_off": captions_off}


def _resolved_music_style(context_pack, style_override: dict) -> str | None:
    """Resolve the same preset and explicit overrides for soundtrack generation as video style."""
    return resolve_style_sync(context_pack, style_override=style_override).get("music")


def _frame_evidence_for_segment(intelligence, segment):
    """Return only a model observation sampled inside this source window."""
    if intelligence is None:
        return None
    start = segment.source_in_ms / 1000
    end = segment.source_out_ms / 1000
    sampled = [item for item in intelligence.frame_evidence if start <= item.time_s < end]
    if not sampled:
        return None
    nearest = min(sampled, key=lambda item: abs(item.time_s - (start + end) / 2))
    return {"time_s": nearest.time_s, "description": nearest.description,
            "model_id": nearest.model_id, "status": "model_observation_unverified"}


def _refresh_prompt_text_styles(brief, prompt: str):
    """Apply corrected prompt-local text styling to cached intent without losing timings."""
    from services.prompt_engine.lexical_extractor import LexicalIntentExtractor
    from shared.contracts.base import revalidate

    parsed = LexicalIntentExtractor._text_overlay_requirements(prompt)
    if not parsed:
        return brief
    by_key = {(item.role, item.text): item for item in parsed}
    fields = ("position", "color", "font_family", "wide_tracking", "glow", "bold", "background")
    overlays = []
    existing_keys = set()
    for existing in brief.text_overlays:
        existing_keys.add((existing.role, existing.text))
        fresh = by_key.get((existing.role, existing.text))
        updates = {field: getattr(fresh, field) for field in fields
                   if fresh is not None and getattr(fresh, field) is not None}
        overlays.append(revalidate(existing, **updates) if updates else existing)
    overlays.extend(item for item in parsed if (item.role, item.text) not in existing_keys)
    return revalidate(brief, text_overlays=tuple(overlays))


def _materialize_prompt_visuals(brief, duration_ms: int, render_dir, job_id: str,
                                width: int = 1080, height: int = 1920,
                                title_position: str | None = None,
                                manual_positions: bool = False):
    """Rasterize exact prompt text and return compiler-ready overlays plus honest effect status."""
    from services.edit_executor.text_overlay import render_text_overlay_asset
    from shared.contracts.base import revalidate
    from shared.contracts.timeline import TextOverlayIR

    requirements = brief.text_overlays
    credits = [item for item in requirements if item.role == "credit"]
    credit_duration = min(2500, max(1000, duration_ms // max(2, len(credits) + 1))) if credits else 0
    overlays = []
    chosen_title_position = title_position or ("lower_third" if height > width else "center")

    for index, requirement in enumerate(requirements):
        if requirement.role == "title":
            requested_position = requirement.position
            safe_position = (chosen_title_position if not manual_positions and height > width and requested_position == "center"
                             and title_position is None else requested_position or chosen_title_position)
            placed = revalidate(requirement, position=title_position or safe_position)
        elif requirement.role == "subtitle" and chosen_title_position == "lower_third" and not manual_positions:
            placed = revalidate(requirement, position="bottom")
        else:
            placed = requirement
        if requirement.role == "title":
            default_start, default_end = 0, min(duration_ms, 4500)
        elif requirement.role == "subtitle":
            default_start, default_end = min(350, max(0, duration_ms - 1)), min(duration_ms, 4500)
        elif requirement.role == "credit":
            credit_index = credits.index(requirement)
            default_start = max(0, duration_ms - (len(credits) - credit_index) * credit_duration)
            default_end = min(duration_ms, default_start + credit_duration)
        else:
            default_start = min(round(duration_ms * 0.42), max(0, duration_ms - 1))
            default_end = min(duration_ms, default_start + min(2500, duration_ms))

        start_ms = round(requirement.start_s * 1000) if requirement.start_s is not None else default_start
        end_ms = round(requirement.end_s * 1000) if requirement.end_s is not None else default_end
        if start_ms >= duration_ms:
            continue
        end_ms = min(duration_ms, end_ms)
        if end_ms <= start_ms:
            continue

        overlay_id = f"text-{index:02d}-{requirement.role}"
        asset_path = render_dir / f"overlay_{job_id}_{index:02d}.png"
        render_text_overlay_asset(placed, width, height, asset_path)
        overlays.append(TextOverlayIR(
            overlay_id=overlay_id,
            role=requirement.role,
            text=requirement.text,
            source_span=requirement.source_span,
            asset_path=str(asset_path),
            start_ms=start_ms,
            end_ms=end_ms,
            position=placed.position or {
                "title": "center", "subtitle": "below_title", "credit": "lower_third", "caption": "lower_third",
            }[requirement.role],
            color=requirement.color or ("magenta" if requirement.role == "title" else "white"),
            font_family=requirement.font_family or ("serif" if requirement.role == "title" else "sans_serif"),
            glow=requirement.glow is True,
            timing_source="prompt" if requirement.start_s is not None or requirement.end_s is not None
            else "presentation_default",
        ))

    unsupported_reasons = {
        "dust_particles": "No particle compositing generator is available in the local render pipeline.",
        "atmospheric_haze": "No volumetric fog/haze synthesis is available in the local render pipeline.",
        "rim_lighting": "The current color balance is global; masked subject relighting is unavailable.",
        "camera_motion": "Source motion is preserved; virtual pan/zoom generation is unavailable.",
    }
    unavailable = [
        {"effect": effect, "status": "unavailable", "reason": reason, "evidence": list(brief.evidence)}
        for effect, reason in unsupported_reasons.items()
        if effect in brief.visual_treatments
    ]
    grain_strength = 2 if "film_grain" in brief.visual_treatments else 0
    return tuple(overlays), grain_strength, unavailable


async def _mark_failed(project_id: str, job_id: str, message: str, trace_id: str | None) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Job, JobState, Project, ProjectStatus
    from app.services.progress import ProgressEvent, Stage, publish_sync

    settings = _settings()
    should_publish = False
    engine = create_async_engine(settings.DATABASE_URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            project = await db.get(Project, project_id)
            job = await db.get(Job, job_id)
            if job is None or job.state in (JobState.CANCELLED.value, JobState.SUCCEEDED.value,
                                            JobState.FAILED.value):
                return
            if project is not None and (job.prompt_version is None or
                                        int(job.prompt_version) == int(project.prompt_version or 1)):
                project.status = ProjectStatus.FAILED.value
                project.status_detail = message[:500]
                should_publish = True
            elif project is not None:
                job.state = JobState.CANCELLED.value
                job.error = "Superseded by a newer project prompt version."
                job.finished_at = datetime.now(timezone.utc)
                await db.commit()
                return
            if job is not None:
                job.state = JobState.FAILED.value
                job.error = message[:2000]
                job.finished_at = datetime.now(timezone.utc)
                should_publish = True
            await db.commit()
    finally:
        for lock_key, lock_token in reversed(held_locks):
            try:
                await idempotency_guard.release(lock_key, lock_token)
            except Exception:
                pass
        await idempotency_guard.close()
        await redis_checkpoints.close()
        await engine.dispose()
    if should_publish:
        publish_sync(settings.REDIS_URL, settings.PROGRESS_CHANNEL_PREFIX, settings.PROGRESS_HISTORY_KEY_PREFIX,
                     settings.PROGRESS_HISTORY_LENGTH,
                     ProgressEvent(project_id=project_id, stage=Stage.FAILED, message=message[:500], job_id=job_id,
                                   trace_id=trace_id))
    redis_cp = CheckpointStore(redis_url=settings.REDIS_URL, namespace="monta:pipeline:checkpoints")
    try:
        await redis_cp.save(
            f"{project_id}:{job_id}",
            {
                "project_id": project_id,
                "job_id": job_id,
                "stage": "failed",
                "error": message[:1000],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            project_id=project_id,
            step="failed",
        )
    except Exception:
        pass
    finally:
        await redis_cp.close()


@app.task(bind=True, name="tasks.run_pipeline", max_retries=MAX_RETRIES, acks_late=True)
def run_pipeline(self: Task, job_id: str, project_id: str, trace_id: str | None = None) -> dict:
    """Run Layers 3–7 for a project. Infrastructure errors retry; content errors fail fast."""
    _ensure_paths()
    try:
        return asyncio.run(_run(job_id, project_id, trace_id))
    except (ConnectionError, OSError) as exc:      # broker, database socket, storage volume
        logger.warning("pipeline infrastructure error", extra={"job_id": job_id, "error": str(exc)})
        if self.request.retries >= MAX_RETRIES:
            asyncio.run(_mark_failed(project_id, job_id, f"infrastructure error: {exc}", trace_id))
            raise
        raise self.retry(exc=exc, countdown=RETRY_BACKOFF_S * (self.request.retries + 1))
    except Exception as exc:
        logger.exception("pipeline failed", extra={"job_id": job_id, "project_id": project_id})
        asyncio.run(_mark_failed(project_id, job_id, f"{type(exc).__name__}: {exc}", trace_id))
        raise


def _ensure_paths() -> None:
    """The worker image mounts backend/ and the repo root; make both importable."""
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for path in (str(root), str(root / "backend")):
        if path not in sys.path:
            sys.path.insert(0, path)
    os.environ.setdefault("PYTHONPATH", str(root))


@app.task(name="tasks.sweep_incoming")
def sweep_incoming(older_than_s: int = 3600) -> dict:
    """Periodic cleanup of upload temp files and expired renders left by interrupted requests."""
    _ensure_paths()
    from app.config import settings
    from services.media_gateway import LocalMediaStorage
    from shared.storage_cleanup import StorageCleanupManager

    removed = LocalMediaStorage(settings.storage_root_path).sweep_incoming(older_than_s)
    cleanup_mgr = StorageCleanupManager(
        storage_root=str(settings.storage_root_path),
        stale_upload_ttl_seconds=float(older_than_s),
    )
    report = cleanup_mgr.sweep_all()
    return {"removed": removed, "reclaimed_bytes": report.reclaimed_bytes}
