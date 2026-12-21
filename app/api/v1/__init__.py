"""Aggregates all v1 routers under a single /api/v1 router."""
from fastapi import APIRouter

from app.api.v1 import (
    admin,
    auth,
    campaigns,
    conversations,
    dashboard,
    kitchen,
    knowledge,
    leads,
    notifications,
    payments,
    shop_media,
    social_accounts,
    tenants,
    users,
    webhooks,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(tenants.router)
api_router.include_router(users.router)
api_router.include_router(social_accounts.router)
api_router.include_router(notifications.router)
api_router.include_router(conversations.router)
api_router.include_router(dashboard.router)
api_router.include_router(knowledge.router)
api_router.include_router(kitchen.router)
api_router.include_router(leads.router)
api_router.include_router(shop_media.router)
api_router.include_router(campaigns.router)
api_router.include_router(payments.router)
api_router.include_router(webhooks.router)
