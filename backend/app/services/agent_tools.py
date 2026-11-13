from datetime import datetime
import json
import logging
from langchain_core.tools import tool

from app.common.exceptions import BusinessException
from app.database import SessionLocal
from app.models.reservation import Reservation
from app.models.user import User
from app.services import equipment_service, kb_service, lab_service, reservation_service

logger = logging.getLogger(__name__)


def user_can_chat(user_id: int) -> bool:
    """同步查询。调用方放到线程里，避免堵在事件循环上。"""
    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        return user is not None and user.status == 1
    finally:
        db.close()


def build_tools(user_id: int):
    """工具是同步函数。LangChain 会把它们丢进线程池。

    数据库会话在工具函数里打开，用完就关。不能把事件循环上创建的会话
    交到另一个线程里用。
    """

    @tool
    def search_lab_docs(query: str) -> str:
        """根据用户的提问检索知识库"""
        try:
            return kb_service.search(query) or "没有检索到相关的资料"
        except Exception:
            logger.exception("tool failed: search_lab_docs")
            return json.dumps({"ok": False, "error": "检索失败"}, ensure_ascii=False)

    @tool
    def list_open_labs(keywords: str = "") -> str:
        """查询开放的实验室列表"""
        db = SessionLocal()
        try:
            keywords = keywords.strip() or None
            page = lab_service.get_lab_page_list(
                db, page=1, page_size=10, keywords=keywords, status=1
            )
            rows = [
                {
                    "id": item.id,
                    "name": item.name,
                    "location": item.location,
                    "capacity": item.capacity,
                    "open_time": item.open_time,
                    "close_time": item.close_time,
                }
                for item in page.list
            ]
            return json.dumps({"total": page.total, "labs": rows}, ensure_ascii=False)
        except Exception:
            logger.exception("tool failed: list_open_labs")
            return json.dumps({"ok": False, "error": "查询实验室失败"}, ensure_ascii=False)
        finally:
            db.close()

    @tool
    def list_lab_equipments(lab_id: int, keywords: str = "") -> str:
        """查询某个实验室的设备列表"""
        db = SessionLocal()
        try:
            keywords = keywords.strip() or None
            page = equipment_service.get_equipment_page_list(
                db, page=1, page_size=10, lab_id=int(lab_id), keywords=keywords
            )
            rows = [
                {
                    "id": item.id,
                    "name": item.name,
                    "lab_id": item.lab_id,
                    "lab_name": item.lab_name,
                    "sepc": item.spec,
                    "quantity": item.quantity,
                    "status": item.status,
                }
                for item in page.list
            ]
            return json.dumps(
                {"total": page.total, "equipments": rows}, ensure_ascii=False
            )
        except Exception:
            logger.exception("tool failed: list_lab_equipments")
            return json.dumps({"ok": False, "error": "查询设备失败"}, ensure_ascii=False)
        finally:
            db.close()

    @tool
    def create_lab_reservation(
        lab_id: int,
        date: str,
        start_time: str,
        end_time: str,
        equipment_id: int | None = None,
        remark: str | None = None,
    ) -> str:
        """创建预约单预约实验室或设备"""
        db = SessionLocal()
        try:
            current_user = db.get(User, user_id)
            if current_user is None or current_user.status != 1:
                return json.dumps(
                    {"ok": False, "error": "用户不存在或已被禁用，请重新登录"},
                    ensure_ascii=False,
                )
            data = Reservation(
                lab_id=lab_id,
                equipment_id=equipment_id,
                date=date,
                start_time=start_time,
                end_time=end_time,
                remark=remark,
            )
            reservation_service.create_reservation(db, current_user, data)
            return json.dumps(
                {
                    "ok": True,
                    "message": "预约已提交，请等待管理员审核",
                    "lab_id": lab_id,
                    "equipment_id": equipment_id,
                    "date": date,
                    "start_time": start_time,
                    "end_time": end_time,
                },
                ensure_ascii=False,
            )
        except BusinessException as exc:
            logger.info("tool business rejected: %s", exc.message)
            return json.dumps({"ok": False, "error": exc.message}, ensure_ascii=False)
        except Exception:
            logger.exception("tool failed: create_lab_reservation")
            return json.dumps({"ok": False, "error": "创建预约失败"}, ensure_ascii=False)
        finally:
            db.close()

    @tool
    def get_today() -> str:
        """获取服务器当前的日期  2026-09-20"""
        now = datetime.now()
        return now.strftime("%Y-%m-%d")

    return [
        search_lab_docs,
        list_open_labs,
        list_lab_equipments,
        create_lab_reservation,
        get_today,
    ]
