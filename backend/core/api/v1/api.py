from fastapi import APIRouter, Depends
from core.auth import set_user_context, get_current_admin
from core.api.v1 import routes_data, routes_platform, routes_auth, routes_jobs
from core.api.v1 import routes_system, routes_desktop, routes_documents, routes_admin_users

api_router = APIRouter()

# Public Probes (Kubernetes liveness/readiness/health checks as per README specification)
api_router.include_router(routes_system.router, prefix="/system", tags=["System Probes"])

# Authenticated Standard User Routes
api_router.include_router(routes_data.router, prefix="/dataset", tags=["Dataset"], dependencies=[Depends(set_user_context)])
api_router.include_router(routes_platform.router, prefix="/platform", tags=["Platform Capabilities"], dependencies=[Depends(set_user_context)])
api_router.include_router(routes_documents.router, prefix="/documents", tags=["Document Intelligence"], dependencies=[Depends(set_user_context)])
api_router.include_router(routes_jobs.router, prefix="/jobs", tags=["Jobs"], dependencies=[Depends(set_user_context)])
api_router.include_router(routes_auth.router, prefix="/auth", tags=["Authentication"])

# Admin Routes (Protected by get_current_admin)
admin_router = APIRouter(dependencies=[Depends(get_current_admin)])
admin_router.include_router(routes_system.admin_system_router, prefix="/system", tags=["System Telemetry"])
admin_router.include_router(routes_admin_users.router, tags=["Account Administration"])

api_router.include_router(admin_router, prefix="/admin")
api_router.include_router(routes_desktop.router, tags=["Desktop & Diagnostics"])
