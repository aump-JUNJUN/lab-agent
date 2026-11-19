from fastapi import APIRouter
from app.api.auth import router as auth_router
from app.api.user import router as user_router
from app.api.files import router as files_router
from app.api.lab import router as lab_router
from app.api.lab_schedule import router as lab_schedule_router
from app.api.closure import router as closure_router
from app.api.equipment import router as equipment_router
from app.api.reservation import router as reservation_router
from app.api.training import router as training_router
from app.api.ai import router as ai_router
from app.api.kb import router as kb_router

api = APIRouter(prefix="/api")

api.include_router(auth_router)
api.include_router(user_router)
api.include_router(files_router)
api.include_router(lab_router)
api.include_router(lab_schedule_router)
api.include_router(closure_router)
api.include_router(equipment_router)
api.include_router(reservation_router)
api.include_router(training_router)
api.include_router(ai_router)
api.include_router(kb_router)
