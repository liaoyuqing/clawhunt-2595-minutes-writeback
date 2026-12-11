"""FastAPI 应用：纪要写回 CRM 的字段映射与写回前差异预览。

接口：
  POST /api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview   生成差异预览
  POST /api/sai/visits/{visit_id}/minutes/{task_id}/writeback           按 preview_id 写回
  GET  /api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview/{preview_id}  回读预览
  GET  /api/sai/health                                                 健康检查（含缓存后端）
  GET  /api/sai/mapping                                                回显当前生效的映射规则
"""
from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .cache import build_cache
from .config import get_settings
from .crm_stub import build_crm_client
from .db import session_scope
from .errors import AppError, ConflictError, NotFoundError, ValidationError
from .mapping import load_mapping
from .models import MinutesTask, Visit
from .preview_builder import PreviewBuilder
from .preview_masking import mask_items
from .writeback import WriteBackItem, WriteBackService, stale_error

ROOT_DIR = Path(__file__).resolve().parent.parent
PREVIEW_ID_PREFIX = "prev_"

_MAPPING = None
_CACHE = None
_CACHE_DESC = ""


def _mapping_path() -> Path:
    """映射文件路径只来自环境变量 SAI_MAPPING_FILE，默认仓库根文件。"""
    settings = get_settings()
    candidate = Path(settings.mapping_file)
    if not candidate.is_absolute():
        candidate = ROOT_DIR / candidate
    return candidate


def _load_mapping():
    """加载并缓存映射规则（进程内单例）。缺键直接报错，不静默降级。"""
    global _MAPPING
    if _MAPPING is None:
        _MAPPING = load_mapping(_mapping_path())
    return _MAPPING


def reset_mapping_cache() -> None:
    """测试改映射文件后重新加载。"""
    global _MAPPING
    _MAPPING = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动期：加载映射规则、装配缓存后端。"""
    global _CACHE, _CACHE_DESC
    settings = get_settings()
    mapping = _load_mapping()
    _CACHE, _CACHE_DESC = build_cache(
        settings.preview_cache_backend, settings.redis_url, settings.preview_cache_ttl_seconds
    )
    app.state.mapping = mapping
    app.state.cache = _CACHE
    app.state.cache_desc = _CACHE_DESC
    print("[sai] 映射规则已加载：" + str(mapping.path) + "（版本 " + mapping.version + "）")
    print("[sai] 预览缓存后端：" + _CACHE_DESC + "，预览有效期 " + str(settings.preview_cache_ttl_seconds) + " 秒")
    yield


def create_app() -> FastAPI:
    """装配应用。"""
    app = FastAPI(
        title="会员空间平台 · 纪要写回 CRM 差异预览服务",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    @app.get("/api/sai/health")
    async def health() -> dict[str, Any]:
        """健康检查：回显缓存后端与映射版本。"""
        mapping = _load_mapping()
        return {
            "status": "ok",
            "mapping_version": mapping.version,
            "mapping_path": mapping.path,
            "cache_backend": app.state.cache_desc,
            "preview_cache_ttl_seconds": get_settings().preview_cache_ttl_seconds,
            "server_time": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/api/sai/mapping")
    async def mapping_info() -> dict[str, Any]:
        """回显当前生效的映射规则（来自 yaml，不是硬编码）。"""
        mapping = _load_mapping()
        return {
            "version": mapping.version,
            "namespace": mapping.namespace,
            "timezone": mapping.timezone,
            "source_fields": mapping.source_fields,
            "targets": {
                name: {
                    "description": rule.description,
                    "table": rule.table,
                    "merge_key": (rule.merge.key_column if rule.merge else None),
                    "fields": {
                        fname: {
                            "label": frule.label,
                            "column": frule.column,
                            "source": frule.source,
                            "type": frule.type,
                            "resolve": frule.resolve,
                        }
                        for fname, frule in rule.fields.items()
                    },
                }
                for name, rule in mapping.targets.items()
            },
        }

    @app.post("/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview")
    async def writeback_preview(visit_id: str, task_id: str, request: Request) -> JSONResponse:
        """生成写回前的差异预览，返回 preview_id。"""
        body = await _read_json(request)
        with session_scope() as session:
            visit = _get_visit(session, visit_id)
            task = _get_task(session, task_id, visit_id)

            payload = dict(task.payload or {})
            if body.get("payload"):
                payload = dict(body["payload"])

            mapping = _load_mapping()
            crm = build_crm_client()
            builder = PreviewBuilder(session, mapping, crm)
            result = builder.build(
                visit_id=str(visit.id),
                task_id=str(task.id),
                payload=payload,
                lead_id=str(visit.lead_id),
                org_id=str(visit.org_id),
                site_id=str(visit.site_id),
                created_by=str(visit.created_by),
                visit_date=visit.visit_date,
                visit_owner_id=str(visit.owner_id),
                visit_summary=visit.summary,
                visit_awaiting=visit.awaiting_feedback,
            )

            preview_id = PREVIEW_ID_PREFIX + uuid.uuid4().hex
            cached = result.to_cache()
            cached["preview_id"] = preview_id
            cached["created_at"] = datetime.now(timezone.utc).isoformat()
            ttl = get_settings().preview_cache_ttl_seconds
            app.state.cache.set(preview_id, cached, ttl)

        summary = {
            "create": sum(1 for i in result.items if i.operation == "create"),
            "update": sum(1 for i in result.items if i.operation == "update"),
            "skip": sum(1 for i in result.items if i.operation == "skip"),
        }
        return JSONResponse(
            status_code=200,
            content={
                "preview_id": preview_id,
                "visit_id": result.visit_id,
                "task_id": result.task_id,
                "expires_in_seconds": ttl,
                "cache_backend": app.state.cache_desc,
                "summary": summary,
                "items": mask_items(
                    [item.to_dict() for item in result.items],
                    get_settings().preview_mask_fields,
                ),
            },
        )

    @app.get("/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview/{preview_id}")
    async def get_preview(visit_id: str, task_id: str, preview_id: str) -> JSONResponse:
        """回读缓存里的预览（供前端展示差异）。"""
        cached = _load_preview(app, preview_id)
        with session_scope() as session:
            load_preview_scope(cached, session, visit_id, task_id)
        public = dict(cached)
        public["items"] = mask_items(
            [
                {k: v for k, v in item.items() if k != "create_values"}
                for item in cached.get("items", [])
            ],
            get_settings().preview_mask_fields,
        )
        return JSONResponse(status_code=200, content=public)

    @app.post("/api/sai/visits/{visit_id}/minutes/{task_id}/writeback")
    async def writeback(visit_id: str, task_id: str, request: Request) -> JSONResponse:
        """按 preview_id 写回 CRM；缺 preview_id 直接 422。"""
        body = await _read_json(request)
        preview_id = body.get("preview_id")
        if not preview_id:
            raise ValidationError(
                "PREVIEW_ID_REQUIRED",
                "写回必须带 preview_id（先预览再写回）",
                {"field": "preview_id"},
            )
        cached = _load_preview(app, preview_id)

        mapping = _load_mapping()
        crm = build_crm_client()
        # 写回在一个事务内完成：check_stale + 多对象写入都在同一个 session_scope，
        # 末尾一次 commit；任一步抛错则整体 rollback（session_scope 见 app/db.py）。
        with session_scope() as session:
            load_preview_scope(cached, session, visit_id, task_id)
            service = WriteBackService(session, mapping, crm)
            changed = service.check_stale(cached)
            if changed:
                raise stale_error(preview_id, changed)
            requested = _parse_items(body.get("items"))
            result = service.write(cached, requested)

        app.state.cache.delete(preview_id)
        return JSONResponse(
            status_code=200,
            content={
                "preview_id": preview_id,
                "visit_id": visit_id,
                "task_id": task_id,
                "written_count": result["written_count"],
                "skipped_count": result["skipped_count"],
                "details": result["details"],
            },
        )

    return app


def load_preview_scope(cached: dict[str, Any], session: Any, visit_id: str, task_id: str) -> Visit:
    """按 URL 取拜访/纪要并校验预览作用域。

    预览已存在但没有对应拜访或任务时，一律按「预览不属于该拜访」返回 404，
    不泄露「这个 visit_id 是否存在」。
    """
    try:
        visit = _get_visit(session, visit_id)
        _get_task(session, task_id, visit_id)
    except NotFoundError as exc:
        raise NotFoundError(
            "PREVIEW_NOT_FOUND",
            "预览不属于该拜访或纪要任务",
            {"reason": "preview_scope_mismatch", "fields": ["visit_id", "task_id"]},
        ) from exc
    assert_preview_scope(cached, visit, task_id)
    return visit


def assert_preview_scope(cached: dict[str, Any], visit: Visit, task_id: str) -> None:
    """校验预览缓存与本次请求的拜访/租户作用域一致。

    预览缓存里带着生成时的 org_id / created_by / lead_id / site_id；
    写回或回读前必须和数据库里的拜访记录逐项比对，防止 A 租户的预览
    被拿到 B 租户的拜访路径下使用（跨租户串数据）。
    """
    expected = {
        "visit_id": str(visit.id),
        "task_id": task_id,
        "org_id": str(visit.org_id),
        "site_id": str(visit.site_id),
        "lead_id": str(visit.lead_id),
        "created_by": str(visit.created_by),
    }
    mismatched = [
        key for key, value in expected.items() if str(cached.get(key) or "") != value
    ]
    if mismatched:
        raise NotFoundError(
            "PREVIEW_NOT_FOUND",
            "预览不属于该拜访或纪要任务",
            {"reason": "preview_scope_mismatch", "fields": mismatched},
        )


def _get_visit(session: Any, visit_id: str) -> Visit:
    """按 id 取拜访记录；非法 UUID 也按不存在处理。"""
    try:
        visit_uuid = uuid.UUID(visit_id)
    except (ValueError, AttributeError) as exc:
        raise NotFoundError("VISIT_NOT_FOUND", "拜访记录不存在：" + str(visit_id)) from exc
    visit = session.get(Visit, visit_uuid)
    if visit is None or visit.deleted_at is not None:
        raise NotFoundError("VISIT_NOT_FOUND", "拜访记录不存在：" + str(visit_id))
    return visit


def _get_task(session: Any, task_id: str, visit_id: str) -> MinutesTask:
    """按 id 取纪要任务，并校验属于该拜访。"""
    try:
        task_uuid = uuid.UUID(task_id)
    except (ValueError, AttributeError) as exc:
        raise NotFoundError("MINUTES_TASK_NOT_FOUND", "纪要抽取任务不存在：" + str(task_id)) from exc
    task = session.get(MinutesTask, task_uuid)
    if task is None or task.deleted_at is not None:
        raise NotFoundError("MINUTES_TASK_NOT_FOUND", "纪要抽取任务不存在：" + str(task_id))
    if str(task.visit_id) != str(visit_id):
        raise ValidationError(
            "TASK_VISIT_MISMATCH",
            "纪要任务与拜访记录不匹配",
            {"visit_id": visit_id, "task_id": task_id},
        )
    return task


def _load_preview(app: FastAPI, preview_id: str) -> dict[str, Any]:
    """取缓存预览；区分已过期与不存在。"""
    cached = app.state.cache.get(preview_id)
    if cached is not None:
        return cached
    ttl_left = app.state.cache.ttl(preview_id)
    if ttl_left == -1:
        raise ConflictError(
            "PREVIEW_EXPIRED",
            "预览已过期（有效期 " + str(get_settings().preview_cache_ttl_seconds) + " 秒），请重新生成预览",
            {"preview_id": preview_id},
        )
    raise NotFoundError("PREVIEW_NOT_FOUND", "预览不存在：" + str(preview_id), {"preview_id": preview_id})


def _parse_items(raw: Any) -> list[WriteBackItem] | None:
    """解析写回请求里可选的 items；None 表示按预览全部写回。"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValidationError("INVALID_ITEMS", "items 必须是数组")
    items = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValidationError("INVALID_ITEMS", "items 的每一项必须是对象")
        missing = [k for k in ("target_object", "target_field", "target_key") if not entry.get(k)]
        if missing:
            raise ValidationError(
                "INVALID_ITEMS",
                "items 缺少必填键：" + ", ".join(missing),
                {"missing": missing},
            )
        items.append(
            WriteBackItem(
                target_object=str(entry["target_object"]),
                target_field=str(entry["target_field"]),
                target_key=str(entry["target_key"]),
                new_value=entry.get("new_value"),
            )
        )
    return items


async def _read_json(request: Request) -> dict[str, Any]:
    """读请求体；不是合法 JSON 时给 422。"""
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValidationError("INVALID_JSON", "请求体不是合法 JSON", {"detail": str(exc)}) from exc
    if not isinstance(data, dict):
        raise ValidationError("INVALID_JSON", "请求体必须是 JSON 对象")
    return data


app = create_app()