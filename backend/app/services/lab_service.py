from operator import or_

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.lab import Lab
from app.models.lab_schedule import LabClosure, LabOpenSchedule
from app.schemas.lab import (
    LabCreateRequest,
    LabResponse,
    LabUpdateRequest,
)
from app.services import lab_schedule_service


def get_lab_page_list(
    db: Session,
    page: int,
    page_size: int,
    keywords: str | None = None,
    status: int | None = None,
):
    """分页模糊查询列表"""
    # select * from lab where name like '%计算机%';
    query = db.query(Lab)
    if keywords:
        query = query.filter(Lab.name.ilike(f"%{keywords}%"))
    if status:
        query = query.filter(Lab.status == status)
    total = query.count()
    items = (
        query.order_by(Lab.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    responses = [LabResponse.model_validate(item) for item in items]
    lab_schedule_service.fill_today_open_info(db, items, responses)
    return PageResponse(list=responses, total=total)


def get_lab(db: Session, lab_id: int):
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    res = LabResponse.model_validate(lab)
    lab_schedule_service.fill_today_open_info(db, [lab], [res])
    return res


def create_lab(db: Session, data: LabCreateRequest):
    """新增"""
    if data.capacity <= 0:
        raise BusinessException(message="容量必须大于 0")
    exist = db.query(Lab).filter(Lab.name == data.name).first()
    if exist:
        raise BusinessException(message="实验室已存在")
    lab = Lab(**data.model_dump(mode="json"))
    db.add(lab)
    try:
        db.flush()
        for row in lab_schedule_service.build_default_schedule(lab.id):
            db.add(row)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="实验室已存在")
    db.refresh(lab)
    res = LabResponse.model_validate(lab)
    lab_schedule_service.fill_today_open_info(db, [lab], [res])
    return res


def update_lab(db: Session, lab_id: int, data: LabUpdateRequest):
    """更新"""
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    if data.capacity is not None and data.capacity <= 0:
        raise BusinessException(message="容量必须大于 0")
    payload = data.model_dump(exclude_none=True, mode="json")
    for filed, value in payload.items():
        setattr(lab, filed, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="实验室已存在")
    db.refresh(lab)
    res = LabResponse.model_validate(lab)
    lab_schedule_service.fill_today_open_info(db, [lab], [res])
    return res


def delete_lab(db: Session, lab_id: int):
    """删除"""
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    try:
        db.query(LabOpenSchedule).filter(LabOpenSchedule.lab_id == lab_id).delete(
            synchronize_session=False
        )
        db.query(LabClosure).filter(LabClosure.lab_id == lab_id).delete(
            synchronize_session=False
        )
        db.delete(lab)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="实验室下存在预约或设备，无法删除")
    except Exception:
        db.rollback()
        raise
