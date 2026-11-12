from operator import or_

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.training import TrainingRecord
from app.schemas.equipment import (
    EquipmentResponse,
    EquipmentCreateRequest,
    EquipmentUpdateRequest,
)


def get_equipment_page_list(
    db: Session,
    page: int,
    page_size: int,
    keywords: str | None = None,
    lab_id: int | None = None,
):
    """分页模糊查询列表"""
    # select * from equipment where name like '%计算机%';
    query = db.query(Equipment)
    if lab_id:
        query = query.filter(Equipment.lab_id == lab_id)
    if keywords:
        query = query.filter(Equipment.name.ilike(f"%{keywords}%"))
    total = query.count()
    items = (
        query.order_by(Equipment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    result = []
    for item in items:
        res = EquipmentResponse.model_validate(item)
        res.lab_name = item.lab.name if item.lab else None
        result.append(res)
    return PageResponse(list=result, total=total)


def get_equipment(db: Session, equipment_id: int):
    """设备详情"""
    equipment = db.query(Equipment).filter(Equipment.id == equipment_id).first()
    if not equipment:
        raise BusinessException(message="实验室设备不存在")
    res = EquipmentResponse.model_validate(equipment)
    res.lab_name = equipment.lab.name if equipment.lab else None
    return res


def _mysql_named_lock(db: Session, name: str) -> bool:
    """MySQL 命名锁。SQLite 测试不支持 GET_LOCK，直接跳过。"""
    if db.get_bind().dialect.name != "mysql":
        return False
    got = db.execute(text("SELECT GET_LOCK(:name, 5)"), {"name": name}).scalar()
    if got != 1:
        raise BusinessException(message="系统繁忙，请稍后重试")
    return True


def _mysql_release_lock(db: Session, name: str) -> None:
    if db.get_bind().dialect.name != "mysql":
        return
    db.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})


def create_equipment(db: Session, data: EquipmentCreateRequest):
    """新增。全库同名用命名锁排队，同一实验室重名由联合唯一索引兜底。"""
    lock_name = f"equipment-name:{data.name}"
    locked = False
    try:
        locked = _mysql_named_lock(db, lock_name)
        exist = db.query(Equipment).filter(Equipment.name == data.name).first()
        if exist:
            raise BusinessException(message="实验室设备已存在")
        equipment = Equipment(**data.model_dump())
        db.add(equipment)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise BusinessException(message="同一个实验室不能存在同名的设备")
        db.refresh(equipment)
        res = EquipmentResponse.model_validate(equipment)
        res.lab_name = equipment.lab.name if equipment.lab else None
        return res
    finally:
        if locked:
            _mysql_release_lock(db, lock_name)


def update_equipment(db: Session, equipment_id: int, data: EquipmentUpdateRequest):
    """更新"""
    equipment = db.query(Equipment).filter(Equipment.id == equipment_id).first()
    if not equipment:
        raise BusinessException(message="实验室设备不存在")
    payload = data.model_dump(exclude_none=True)
    lab_id = payload.get("lab_id", equipment.lab_id)
    name = payload.get("name", equipment.name)
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    exist = (
        db.query(Equipment)
        .filter(
            Equipment.lab_id == lab_id,
            Equipment.name == name,
            Equipment.id != equipment.id,
        )
        .first()
    )
    if exist:
        raise BusinessException(message="同一个实验室不能存在同名的设备")

    for filed, value in payload.items():
        setattr(equipment, filed, value)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="同一个实验室不能存在同名的设备")
    db.refresh(equipment)
    res = EquipmentResponse.model_validate(equipment)
    res.lab_name = equipment.lab.name if equipment.lab else None
    return EquipmentResponse.model_validate(equipment)


def delete_equipment(db: Session, equipment_id: int):
    """删除"""
    equipment = db.query(Equipment).filter(Equipment.id == equipment_id).first()
    if not equipment:
        raise BusinessException(message="实验室设备不存在")
    try:
        db.query(TrainingRecord).filter(
            TrainingRecord.equipment_id == equipment_id
        ).delete(synchronize_session=False)
        db.delete(equipment)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="设备已被预约引用，无法删除")
    except Exception:
        db.rollback()
        raise
