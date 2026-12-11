# 纪要写回 CRM：字段映射与写回前差异预览

把拜访纪要的结构化 JSON 按 **唯一事实源** `sai_minutes_mapping.yaml` 映射到 CRM 对象，
写回前先产出一份逐项差异预览（`preview_id`，缓存 30 分钟），人工确认后再按预览写回。
预览后 CRM 数据被他人改动、或人工锁定字段被强行写回，都会被服务端拒绝。

## 目录

```
app/
  main.py             FastAPI 入口与四个接口
  mapping.py          从 SAI_MAPPING_FILE 指定的文件加载映射规则（缺键/越界启动即报错）
  preview_builder.py  纪要 + CRM 当前值 -> 逐条差异（create / update / skip）
  writeback.py        写回校验（preview_id / updated_at / 字段锁）与落库
  relative_dates.py   5 种相对时间按拜访日期换算
  crm_stub.py         CRM 读取接口桩（对接点）
  cache.py            预览缓存接口 + 进程内内存实现（仅显式启用）
  cache_redis.py      Redis 预览缓存实现
  models.py           7 张业务表（SQLAlchemy 2）
  db.py / config.py / errors.py
alembic/              0001 建表迁移
sai_minutes_mapping.yaml  映射规则事实源（路径由 SAI_MAPPING_FILE 指定）
tests/                单元测试 + 接口测试（真连 PostgreSQL 16 / Redis）
docs/checks/          实跑证据（测试日志、预览样例、相对时间对照表）
```

## 依赖与环境

- Python 3.11（`requirements.txt` 固定主版本区间）
- PostgreSQL 16 + pgvector（业务表与 CRM 桩都落在该库）
- Redis 7.2（预览缓存，生产默认；不可用时启动失败，不自动降级）
- 连接信息只从环境变量读取，仓库内不保存任何地址或口令：

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | SQLAlchemy 连接串（`postgresql+psycopg://`），也可用 `PG16_URL` |
| `REDIS_URL` | 生产必填 | Redis 连接串；后端为 redis 时未配置或连不上会启动失败 |
| `PREVIEW_CACHE_BACKEND` | 否 | `redis`（默认）/ `memory`；memory 仅限单进程开发/测试，已移除 auto 降级 |
| `PREVIEW_CACHE_TTL_SECONDS` | 否 | 预览有效期，默认 `1800` 秒 |
| `SAI_MAPPING_FILE` | 否 | 映射文件路径（只作路径字符串使用，必须是仓库根内文件；默认 `sai_minutes_mapping.yaml`） |
| `SAI_TIMEZONE` | 否 | 业务时区，默认 `Asia/Shanghai` |
| `PREVIEW_MASK_FIELDS` | 否 | 预览响应里要脱敏的字段名，逗号分隔（如 `budget_signal,role`）；不设则原样返回 |

安装与建表：

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/alembic upgrade head
```

Windows 下把 `.venv/bin/` 换成 `.venv\\Scripts\\`。

### 一键起评审环境（可选）

仓库带 `docker-compose.yml`：PostgreSQL 16 + pgvector 与 Redis 7.2 各一个容器，
只用于评审/离线复跑；`.env.example` 给出与之配套的连接串（只有示例值）。

```bash
docker compose up -d
cp .env.example .env
```

不装 Docker 时，按上表设置 `DATABASE_URL` 与 `REDIS_URL` 连已有实例即可。

### 不依赖数据库的离线自检

相对时间换算、预览失效判定、预览作用域校验、响应脱敏都是纯函数，可以离线单测（不需要 PG/Redis）：

```bash
.venv/bin/python -m pytest tests/test_relative_dates.py tests/test_stale_pure.py tests/test_preview_scope.py tests/test_preview_mask.py tests/test_mapping_env.py -q
```

这五个文件（相对时间、失效纯函数、作用域、脱敏、映射注入）都标了「无需数据库」；数据库用例统一带 `pytestmark = pytest.mark.db`，
只有它们才会请求 PG/Redis 夹具。实测输出见 `docs/checks/pytest-offline.log`（25 passed）。

### 相对时间换算规则

基准日永远是 `visit.visit_date`（拜访日期），不是执行当天；周一为周首。

| 原文 | 语义口径 | 规则 | 2026-11-25（周三）举例 |
| --- | --- | --- | --- |
| 下周三 | 具体日 | 下一自然周的周三 | → 2026-12-02 |
| 月底前 | 模糊表述 | 允许月底前任何一天，落库取当月最后一天作为**截止日**（2 月取 28/29 号） | → 2026-11-30 |
| 本周五 | 具体日 | 拜访所在周的周五；已早于基准日则顺延一周并记 `rolled_forward` | → 2026-11-27 |
| 三天内 | 模糊表述 | 拜访日不计入，自次日起满 3 个自然日，**截止日**取最后一天 | → 2026-11-28 |
| 下个月初 | 具体日 | 次月 1 号 | → 2026-12-01 |

三处口径说明：

1. 输出统一是「截止日」——模糊表述取最晚可接受日期，供跟进待办落库；`ResolvedDate.semantics`
   标记是 `deadline` / `fuzzy_deadline` / `within_deadline`，调用方需要时可区分。
2. 「三天内」自拜访**次日**起算 3 个自然日（11-26、27、28），截止日 11-28；拜访日当天不计入。
3. 同义写法一并支持：`月底`、`本月底前`、`3天内`、`三天以内`、`三天之内`。

无法识别时抛 `RELATIVE_DATE_UNSUPPORTED`，不静默改期。

启动：

```bash
.venv/bin/uvicorn app.main:app --port 8000
```

启动日志会打印映射规则版本、缓存后端与预览有效期，便于确认当前生效配置。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview` | 生成差异预览，返回 `preview_id` |
| GET | `/api/sai/visits/{visit_id}/minutes/{task_id}/writeback-preview/{preview_id}` | 回读预览 |
| POST | `/api/sai/visits/{visit_id}/minutes/{task_id}/writeback` | 按 `preview_id` 写回 |
| GET | `/api/sai/health` | 健康检查（缓存后端、映射版本） |
| GET | `/api/sai/mapping` | 回显当前生效的映射规则 |

预览请求体可直接给结构化纪要（覆盖库里已存的抽取结果），便于联调：

```json
{
  "payload": {
    "summary": "拜访摘要",
    "needs": [{"need_type": "exhibition_space", "details": "需要标准展示位"}],
    "decision_makers": [{"name": "联系人甲", "role": "决策人", "contact_key": "contact-a"}],
    "next_steps": [{"text": "下周三前给方案", "owner_side": "我方", "due": "下周三"}],
    "objections": ["担心人流"],
    "budget_signal": "预算信号"
  }
}
```

预览响应的每一行差异含 `operation`（仅 `create` / `update` / `skip`）、
`target_object`、`target_field`、`target_key`、`current_value`、`new_value` 六项定位与值，外加 `reason`。
不会出现「同一目标对象 + 同一归并键 + 同一字段」的重复行；纪要里同类条目先按归并键合并成一项。

写回请求体：

```json
{"preview_id": "prev_...", "items": [{"target_object": "lead_need", "target_field": "details", "target_key": "exhibition_space", "new_value": "..."}]}
```

`items` 省略时按预览中的全部 `create` / `update` 项写回；预览里的 `skip` 项永不写回。
缺少 `preview_id` 直接 422，不会退化成「没预览也照写」。

## 映射规则

映射文件是非密钥业务数据（不含连接串/口令），路径只来自环境变量 `SAI_MAPPING_FILE`；
读取前校验解析后的路径必须位于仓库根目录内，越界直接拒绝，环境变量只当路径字符串处理、不经过 shell。

| 纪要字段 | 目标对象 | 目标字段 | 规则 |
| --- | --- | --- | --- |
| `summary` | 拜访记录 | `summary` | 正文覆盖写 |
| `next_steps`（`owner_side=对方`） | 拜访记录 | `awaiting_feedback` | 多条用「；」合并，形成「待对方反馈」 |
| `objections` | 线索 | `risk_notes` | 多条用「；」合并为风险备注 |
| `budget_signal` | 线索 | `budget_signal` | 文本写入预算信号字段 |
| `needs[].details` | 线索需求明细 | `details` | 按 `need_type` 归并；已存在则 `update`，不重复 `create` |
| `decision_makers[].role` | 线索联系人 | `role` | 按 `contact_key`（缺失时退化用 `name`）归并 |
| `next_steps`（`owner_side=我方`） | 跟进待办 | `owner_id` / `due_date` | 按 `task_key`（来源 `text`）归并；负责人默认拜访负责人 |

相对时间一律以 **拜访日期** 为基准换算，不使用执行当天日期：

| 写法 | 语义 | 规则 | 拜访日期 2026-11-25 时的结果 |
| --- | --- | --- | --- |
| 下周三 | 具体日 | 下一自然周的周三 | 2026-12-02 |
| 月底前 | 模糊（取截止日） | 当月最后一天 | 2026-11-30 |
| 本周五 | 具体日 | 本周周五；早于拜访日期则顺延一周 | 2026-11-27 |
| 三天内 | 模糊（取截止日） | 次日起算 3 个自然日，取最后一天 | 2026-11-28 |
| 下个月初 | 具体日 | 次月 1 号 | 2026-12-01 |

无法识别的写法返回 422 `RELATIVE_DATE_UNSUPPORTED`，不会静默改期。

## 错误码

| HTTP | code | 触发条件 |
| --- | --- | --- |
| 422 | `PREVIEW_ID_REQUIRED` | 写回未带 `preview_id` |
| 404 | `PREVIEW_NOT_FOUND` | 预览不存在、不属于该拜访 / 纪要任务，或作用域（org_id / created_by / site_id / lead_id）与当前拜访不一致 |
| 409 | `PREVIEW_EXPIRED` | 预览超过有效期 |
| 409 | `PREVIEW_STALE` | 预览涉及的 CRM 记录 `updated_at` 已变化（含期间被新建 / 删除） |
| 422 | `FIELD_LOCKED` | 写回请求手工塞入被人工锁定的字段 |
| 422 | `ITEM_NOT_WRITABLE` | 写回项在预览中为 `skip` |
| 422 | `ITEM_NOT_IN_PREVIEW` | 写回项不在该预览的差异清单里 |

`PREVIEW_STALE` 的判定是「`updated_at` 不相等即失效」，不依赖本机时钟大小比较；
被改动对象的 `target_object` / `target_key` / 新旧 `updated_at` 会在 `details.changed` 里返回。

## 测试

测试真连 PostgreSQL 16 与 Redis（不是 SQLite / 假 Redis），建表走 Alembic 迁移，
每个用例前清空业务表，结束后清理。运行：

```bash
.venv/bin/python -m pytest -q
```

预期输出：`43 passed`，EXIT=0。用例分布：

- `tests/test_mapping_needs.py`：AC1，同类需求 `update` 不 `create`、同纪要多条合并、
  新类型才 `create`、归并键不是文本相似度（4 个用例）
- `tests/test_relative_dates.py`：AC2，5 种相对时间 + 同义写法 + 顺延规则 + 非法写法（9 个用例）
- `tests/test_preview_stale.py`：AC3，正常写回、`updated_at` 变化 409、无关记录不误伤、
  预览过期 409、未知预览 404（5 个用例）
- `tests/test_locked_fields.py`：AC4，字段锁 `skip` + reason、对象级 `*` 锁、锁优先于「值一致」、
  手工塞锁定字段 422（4 个用例）
- `tests/test_api_flow.py`：接口契约、`preview_id` 必填、完整写回持久化、回读、错误码（5 个用例）
- `tests/test_stale_pure.py`：失效判定的纯函数部分（6 个用例，可离线跑）
- `tests/test_preview_scope.py`：预览作用域校验（4 个用例，可离线跑）
- `tests/test_preview_mask.py`：响应脱敏（3 个用例，可离线跑）
- `tests/test_mapping_env.py`：映射规则环境变量注入（2 个用例，可离线跑）

数据库用例都带 `@pytest.mark.db`；纯函数用例不带该标记，因此不请求数据库夹具。

显式用内存后端跑同一条命令（仅单进程）：

```bash
PREVIEW_CACHE_BACKEND=memory .venv/bin/python -m pytest -q
```

## 证据

`docs/checks/` 下是真实运行产物：

- `pg16-check.log`：PostgreSQL 16 + pgvector 连通性与版本
- `pytest.log`：Redis 后端全套测试原始输出（含 EXIT）
- `pytest-offline.log`：不设 `DATABASE_URL` 时纯函数用例的原始输出（22 passed）
- `pytest-memory.log`：memory 后端全套测试原始输出（显式 PREVIEW_CACHE_BACKEND=memory）
- `preview-sample.json`：真实数据库种数据后生成的预览响应
- `writeback-sample.json`：对同一预览执行写回后的响应
- `date-table.md`：5 种相对时间的实际换算结果

## CRM 对接点

`app/crm_stub.py` 是读取当前值与字段锁的唯一入口：

- `get_visit` / `get_lead`：读单个对象的字段当前值与 `updated_at`
- `list_merged`：按线索读某一类明细的全部记录（归并定位）
- `get_field_locks`：读人工锁定元数据（`target_field=*` 表示整对象锁定，`target_key` 为空表示全量）

工单 S2-CRM 就绪后，把上述方法换成真实 HTTP 客户端实现即可；
预览构建、失效判定、写回三段逻辑保持不变。缓存同理：`cache.py` 定义接口，
`cache_redis.py` 为生产实现，`PREVIEW_CACHE_BACKEND=memory` 仅用于无 Redis 的本地开发。

## 安全

- 仓库与代码不包含任何连接口令；运行期只从环境变量读取。
- 预览缓存只存业务字段差异，不存凭证；写回成功后立即删除对应 `preview_id`。
- 预览缓存里带着生成时的 `org_id` / `created_by` / `site_id` / `lead_id`；回读与写回前逐项比对
  当前拜访记录，不一致按 `PREVIEW_NOT_FOUND` 拒绝（换租户、换创建人都不行）。
- 写回的 `check_stale` 与多对象落库在同一个 `session_scope` 事务里，末尾一次 commit；
  任一步失败整体 rollback，不会出现「一半写好一半没写」。
- 比对 `updated_at` 前对预览涉及的记录加行级锁（`SELECT ... FOR UPDATE`），锁持有到提交，
  并发写回不会「检查时没变、提交前被改掉」；后到者会拿到 409 `PREVIEW_STALE` 而不是覆盖别人。
- 预览缓存只存业务字段差异（不含连接串/口令），key 是一次性 128 位随机 `preview_id`，
  TTL 1800 秒且写回成功即删除；回读/写回都要通过 `org_id`/`created_by`/`site_id`/`lead_id` 作用域校验。
- 所有业务表统一 `org_id` / `site_id` / `created_by` 审计字段与 `deleted_at` 软删除。