import logging

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.database import get_db
from app.models.user import User
from app.utils.jwt import decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")
logger = logging.getLogger(__name__)


def _load_user_from_token(token: str, db: Session) -> User:
    """解码 JWT 并加载可用用户；失败统一 HTTP 401。"""
    try:
        payload = decode_access_token(token)
    except Exception:
        logger.info("auth failed: invalid token")
        logger.debug("auth token decode failed", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效，请重新登录"
        )

    user_id = payload.get("user_id")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的登录凭证"
        )

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在，请重新登录",
        )
    if user.status != 1:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="用户被禁用"
        )
    return user


def get_current_user(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> User:
    """JWT 鉴权，只返回 User。"""
    return _load_user_from_token(token, db)


def get_current_user_and_token(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> tuple[User, str]:
    """JWT 鉴权，同时返回原始 token（供 MCP / Agent 缓存指纹）。"""
    return _load_user_from_token(token, db), token


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    """判断 JWT 内角色是否为 admin。"""
    if current_user.role != "admin":
        raise BusinessException(message="无权限访问", code=403)
    return current_user
