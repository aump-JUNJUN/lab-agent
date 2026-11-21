"""
账本这张表的全部操作：收钥匙、算参数哈希、入口检查、按状态回放或放行、改成成功或失败、以及过期清理。

创建预约的幂等账本。

账本表 request_idempotency 只记录「同一次确认」，不保存预约本身的业务状态。
任何调用 POST /api/reservation 的一方，只要带上 Idempotency-Key，都走这里。
现在的浏览器不带这把钥匙，所以页面创建仍是普通插入。

一次带钥匙的创建分成三笔提交，不是一个数据库事务：

1. 入口检查（begin）：先按「用户 + 钥匙」查账本。没有记录就插入 processing 并马上提交。
   这一笔单独提交，是为了让后到的相同请求看见「正在处理」，不要同时进预约表。
2. 放行后的业务：预约插入和账本改成 success 在同一次 commit 里，由 reservation_service 提交。
   要么两样都留下，要么两样都没有。
3. 业务没写成（mark_failed）：先回滚这次没写完的预约，再把账本改成 failed 单独提交。
   预约表不留这张单，同一把钥匙以后还可以重试。

已经 success 的记录不再执行业务，直接把第一次的 {id, status, status_text} 回放出去。

"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.config import settings
from app.database import SessionLocal
from app.models.request_idempotency import RequestIdempotency
from app.schemas.reservation import ReservationCreateRequest
from app.utils.datetime_utils import current_datetime

logger = logging.getLogger(__name__)

# 账本里的操作名。L2.1 只有创建；取消、签到、签退靠状态机，不进这张表。
OP_CREATE = "create"

# 一行账本只有这三种状态。processing 是门口的「正在办」。
STATUS_PROCESSING = "processing"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"

# 钥匙是调用方传来的不透明字符串。先去空格、转小写，再限制长度和字符集。
# 转小写是因为 MySQL 默认唯一索引不区分大小写，SQLite 区分；统一之后两边行为一致。
_KEY_RE = re.compile(r"^[a-z0-9._:-]{8,128}$")


@dataclass(frozen=True)
class BeginResult:
    """begin 的结果。

    replay 有值：这次不用再创建，接口直接把这份首次响应返回给调用方。
    replay 为空：record_id 对应的那一行已经是 processing，调用方可以继续做业务。
    """

    record_id: int
    replay: dict | None = None


def normalize_key(raw: str) -> str:
    """把请求头里的 Idempotency-Key 收成账本里存储的那把钥匙。格式不对就拒绝，此时还没写账本。"""
    key = (raw or "").strip().lower()
    if not _KEY_RE.fullmatch(key):
        raise BusinessException(
            message="幂等键格式不合法",
            code=422,
            reason_code="IDEMPOTENCY_KEY_INVALID",
        )
    return key


def canonical_create_payload(data: ReservationCreateRequest) -> dict:
    """抽出参与「是不是同一次请求」判断的字段。

    不放 user_id：用户已经在唯一约束 (user_id, idempotency_key) 里。
    course、remark 去掉首尾空格，None 和空串看成一样。
    items 按设备 id 和数量排序，前端把两条设备对调顺序，哈希仍然相同。
    不做语义合并，例如不把 10:00 和 10:00:00 当成同一个时间。
    """
    return {
        "lab_id": data.lab_id,
        "date": data.date.strip(),
        "start_time": data.start_time.strip(),
        "end_time": data.end_time.strip(),
        "purpose": data.purpose.value,
        "people_count": data.people_count,
        "course": (data.course or "").strip(),
        "remark": (data.remark or "").strip(),
        "items": sorted(
            (
                {
                    "equipment_id": item.equipment_id,
                    "quantity": item.quantity,
                }
                for item in data.items
            ),
            key=lambda row: (row["equipment_id"], row["quantity"]),
        ),
    }


def build_request_hash(data: ReservationCreateRequest) -> str:
    """服务端自己算请求哈希，不信任「这把钥匙一定对应这组参数」。

    同一把钥匙配了不同哈希，begin 会拒绝，避免一次确认被拿去创建另一张预约。
    结果是 64 位小写十六进制，放进 request_hash 这一列。
    """
    canonical = json.dumps(
        canonical_create_payload(data),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def begin(
    db: Session,
    *,
    user_id: int,
    key: str,
    operation: str,
    request_hash: str,
) -> BeginResult:
    """入口检查：决定这次请求是回放、拒绝、接着做，还是先在门口排队。

    返回 replay 时，调用方直接把首次结果交出去，不再进预约表。
    否则 record_id 那一行已经是 processing，并且已经提交，后到的请求能看见它。
    """
    existing = _find(db, user_id, key)
    if existing is not None:
        return _classify(db, existing, operation, request_hash)

    # 账本里还没有这把钥匙。先占一行 processing，提交之后才去做预约。
    row = RequestIdempotency(
        user_id=user_id,
        idempotency_key=key,
        operation=operation,
        request_hash=request_hash,
        status=STATUS_PROCESSING,
    )
    db.add(row)
    try:
        db.flush()  # 这里就触发唯一约束，同时拿到 id，不必等 commit 后再 refresh
        record_id = row.id
        db.commit()  # 入口这一笔单独提交，不和后面的预约绑在一起
    except IntegrityError:
        # 两个请求几乎同时进来，都以为账本里没有这把钥匙。后到的插入会被唯一约束挡住。
        db.rollback()
        existing = _find(db, user_id, key)
        if existing is None:
            raise _in_progress()
        return _classify(db, existing, operation, request_hash)

    logger.info(
        "idempotency begin: record_id=%s user_id=%s operation=%s",
        record_id,
        user_id,
        operation,
    )
    return BeginResult(record_id=record_id)


def mark_success(db: Session, record_id: int, payload: dict) -> None:
    """业务已经通过，把账本改成 success。只更新，不在这里 commit。

    调用方要把这次更新和预约插入放进同一次提交。
    payload 就是首次响应 {id, status, status_text}，以后回放的就是这一份。
    条件里带着 status = processing：如果这行已经被别人改掉，rowcount 不是 1，
    宁可让整笔预约回滚，也不留下一张无法回放的预约。
    """
    result = db.execute(
        update(RequestIdempotency)
        .where(
            RequestIdempotency.id == record_id,
            RequestIdempotency.status == STATUS_PROCESSING,
        )
        .values(status=STATUS_SUCCESS, response=payload)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise BusinessException(
            message="幂等记录状态异常",
            code=500,
            reason_code="IDEMPOTENCY_STATE_LOST",
        )


def mark_failed(
    db: Session,
    record_id: int,
    exc: BusinessException | None = None,
) -> None:
    """业务没写成。先丢掉这次没提交的预约，再把账本记成 failed。

    座位不足、实验室关闭这类结果不永久缓存。记成 failed 之后，同一把钥匙、同一组参数还可以再试。
    response 只留原因码和截短的提示，不存堆栈、SQL 和完整请求体。
    这一笔自己失败时只记日志：账本留在 processing，等超过 stale 秒数后由下一次请求接管。
    不能因为收尾失败把原来的业务异常盖掉。
    """
    response = None
    if exc is not None:
        response = {
            "reason_code": exc.reason_code,
            "message": (exc.message or "")[:200],
        }
    try:
        db.rollback()  # 清掉本次业务事务里还没提交的预约
        db.execute(
            update(RequestIdempotency)
            .where(
                RequestIdempotency.id == record_id,
                RequestIdempotency.status == STATUS_PROCESSING,
            )
            .values(status=STATUS_FAILED, response=response)
            .execution_options(synchronize_session=False)
        )
        db.commit()  # failed 单独提交。入口时的 processing 早就落库了，回滚不会把它撤掉
        logger.info(
            "idempotency failed: record_id=%s reason_code=%s message=%s",
            record_id,
            None if response is None else response["reason_code"],
            "" if response is None else response["message"],
        )
    except Exception:
        db.rollback()
        logger.exception("idempotency mark_failed failed: record_id=%s", record_id)


def cleanup_expired(
    *,
    now=None,
    limit: int = 500,
) -> int:
    """按 create_time 删掉超过保留时长的账本，不分成功还是失败。

    默认保留 24 小时。过期之后同一把钥匙再来，会被当成一次新的创建。
    先查出 id 再按 id 删除：MySQL 不让一条 DELETE 的子查询里再带 LIMIT。
    每次最多 500 行。用独立会话，不放进创建请求那条事务里。
    预约扫描每分钟会调用一次；扫描日志打完之后才清理，清理失败不把扫描本身算成失败。
    """
    db = SessionLocal()
    try:
        cutoff = (now or current_datetime()) - timedelta(
            hours=settings.LAB_AGENT_IDEMPOTENCY_RETAIN_HOURS
        )
        ids = [
            row_id
            for (row_id,) in (
                db.query(RequestIdempotency.id)
                .filter(RequestIdempotency.create_time < cutoff)
                .order_by(RequestIdempotency.id)
                .limit(limit)
                .all()
            )
        ]
        if not ids:
            return 0
        deleted = (
            db.query(RequestIdempotency)
            .filter(RequestIdempotency.id.in_(ids))
            .delete(synchronize_session=False)
        )
        db.commit()
        logger.info("idempotency cleanup: deleted=%s", deleted)
        return deleted
    finally:
        db.close()


def _find(db: Session, user_id: int, key: str) -> RequestIdempotency | None:
    """按唯一约束的两列查找。不同用户可以用同一把钥匙，互不影响。"""
    return (
        db.query(RequestIdempotency)
        .filter(
            RequestIdempotency.user_id == user_id,
            RequestIdempotency.idempotency_key == key,
        )
        .first()
    )


def _classify(
    db: Session,
    row: RequestIdempotency,
    operation: str,
    request_hash: str,
    *,
    retry: bool = True,
) -> BeginResult:
    """账本里已经有这把钥匙时，按当前状态决定放行、回放还是拦住。

    success：回放首次响应，业务不再执行。
    failed：同一把钥匙、同一组参数，把状态抢回 processing，允许再做一次业务。
    processing 且未超过 stale 秒数：另一个请求还在办，返回「处理中」。
    processing 且已经超时：认为上次进程中断了，把这行接过来重新执行。
    """
    # 复活和抢占都会 commit，先把 id 取出来，避免提交后访问过期对象。
    record_id = row.id
    if row.operation != operation or row.request_hash != request_hash:
        # 钥匙相同但参数变了。保留原来的记录，不覆盖，也不放行。
        logger.info(
            "idempotency conflict: user_id=%s reason_code=%s",
            row.user_id,
            "IDEMPOTENCY_KEY_REUSED",
        )
        raise BusinessException(
            message="同一个幂等键不能用于不同的请求参数",
            code=409,
            reason_code="IDEMPOTENCY_KEY_REUSED",
        )

    if row.status == STATUS_SUCCESS:
        if not isinstance(row.response, dict):
            # 成功记录却没有可回放的响应，不能假装创建成功。
            raise BusinessException(
                message="幂等记录状态异常",
                code=500,
                reason_code="IDEMPOTENCY_STATE_LOST",
            )
        return BeginResult(record_id=record_id, replay=row.response)

    if row.status == STATUS_FAILED:
        if _rearm_failed(db, record_id):
            return BeginResult(record_id=record_id)
        # 没抢到：这段时间里另一请求已经把 failed 改掉了。重读一次，按新状态再分类。
        if retry:
            return _reclassify(db, record_id, operation, request_hash)
        raise _in_progress()

    # 还是 processing。超时才能接管；没超时说明前一个请求还拿着执行权。
    if _claim_stale(db, record_id):
        return BeginResult(record_id=record_id)
    raise _in_progress()


def _reclassify(db, record_id, operation, request_hash) -> BeginResult:
    """抢占失败后重新读这一行。retry=False，最多重读一次，避免两个请求互相让路转圈。"""
    db.expire_all()
    row = db.query(RequestIdempotency).filter(RequestIdempotency.id == record_id).first()
    if row is None:
        raise _in_progress()
    return _classify(db, row, operation, request_hash, retry=False)


def _in_progress() -> BusinessException:
    """相同请求还在处理。调用方应稍后查询，不要换一把钥匙再提交。"""
    return BusinessException(
        message="相同请求正在处理中，请稍后查看结果",
        code=409,
        reason_code="IDEMPOTENCY_IN_PROGRESS",
    )


def _rearm_failed(db: Session, record_id: int) -> bool:
    """把 failed 抢回 processing。条件更新保证同时来的两个重试只有一个 rowcount 是 1。"""
    result = db.execute(
        update(RequestIdempotency)
        .where(
            RequestIdempotency.id == record_id,
            RequestIdempotency.status == STATUS_FAILED,
        )
        .values(
            status=STATUS_PROCESSING,
            response=None,
            update_time=current_datetime(),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def _claim_stale(db: Session, record_id: int) -> bool:
    """processing 超过 LAB_AGENT_IDEMPOTENCY_PROCESSING_STALE_SECONDS 才允许接管。

    默认 300 秒。用 update_time 判断，并且条件更新只让一个请求把时间刷新成现在。
    没超时的行改不到，rowcount 是 0，调用方返回「处理中」。
    """
    now = current_datetime()
    cutoff = now - timedelta(seconds=settings.LAB_AGENT_IDEMPOTENCY_PROCESSING_STALE_SECONDS)
    result = db.execute(
        update(RequestIdempotency)
        .where(
            RequestIdempotency.id == record_id,
            RequestIdempotency.status == STATUS_PROCESSING,
            RequestIdempotency.update_time <= cutoff,
        )
        .values(status=STATUS_PROCESSING, update_time=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1
