"""REST API router registry. Each feature module exposes ``router``; register it here."""

from fastapi import APIRouter

from downtube.api import (
    auth,
    dashboard,
    downloads,
    health,
    imports,
    library,
    likes,
    local_fetch,
    settings,
    setup,
    shared,
    subscriptions,
    users,
)

api_router = APIRouter()
api_router.include_router(health.router)
for _module in (
    auth,
    setup,
    dashboard,
    subscriptions,
    likes,
    downloads,
    imports,
    local_fetch,
    library,
    shared,
    settings,
    users,
):
    api_router.include_router(_module.router)
