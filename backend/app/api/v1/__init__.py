"""Version 1 of the REST API. Domain routers are mounted under /api/v1 by app.main."""

from fastapi import APIRouter

from app.api.v1 import admin, auth, doctor

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(doctor.router)
api_router.include_router(admin.router)
