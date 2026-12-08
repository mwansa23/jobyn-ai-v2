"""Aggregate API router for Jobyn AI."""

from fastapi import APIRouter

from backend.api.routes import admin_jobs
from backend.api.routes import admin_stats
from backend.api.routes import admin_users
from backend.api.routes import admin_vacancies
from backend.api.routes import application_copilot
from backend.api.routes import applications
from backend.api.routes import auth
from backend.api.routes import career
from backend.api.routes import collector
from backend.api.routes import jobs
from backend.api.routes import prototype
from backend.api.routes import resume
from backend.api.routes import tailoring
from backend.api.routes import users

api_router = APIRouter(prefix="/api/v1")

# Authentication endpoints
api_router.include_router(auth.router)

# Administrator-only job import endpoints
api_router.include_router(admin_jobs.router)
api_router.include_router(admin_vacancies.router)
api_router.include_router(admin_users.router)
api_router.include_router(admin_stats.router)

# User profile endpoints
api_router.include_router(users.router)

# Resume upload and candidate profile endpoints
api_router.include_router(resume.router)

# Job discovery and matching endpoints
api_router.include_router(jobs.router)

# Career navigator and skill gap analysis endpoints
api_router.include_router(career.router)

# AI Application Copilot — cover letter generation
api_router.include_router(application_copilot.router)

# Application tracking engine
api_router.include_router(applications.router)

# Machine-to-machine collector ingestion
api_router.include_router(collector.router)

# AI Prototype endpoints
api_router.include_router(prototype.router)

# CV Tailoring Studio endpoints
api_router.include_router(tailoring.router)