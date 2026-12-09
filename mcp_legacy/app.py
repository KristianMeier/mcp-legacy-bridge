"""Samler serveren: indstillinger, register, værktøjer, ressourcer og dispatcher."""

from __future__ import annotations

from dataclasses import dataclass

from mcp_legacy.config import Settings
from mcp_legacy.db.query import Database
from mcp_legacy.db.semantic import SemanticLayer
from mcp_legacy.protocol.dispatcher import Dispatcher
from mcp_legacy.security.audit import AuditLog
from mcp_legacy.server import resources, tools
from mcp_legacy.server.business import BusinessService, register_business
from mcp_legacy.server.knowledge import Knowledge
from mcp_legacy.server.registry import Registry


@dataclass(slots=True)
class App:
    settings: Settings
    registry: Registry
    dispatcher: Dispatcher
    audit: AuditLog
    db: Database
    layer: SemanticLayer


def build_app(settings: Settings | None = None) -> App:
    settings = settings or Settings.from_env()
    audit = AuditLog(settings.audit_log_path)
    registry = Registry(audit=audit)
    if settings.debug_tools:
        tools.register_debug_tools(registry)
    layer = SemanticLayer.load()
    db = Database(settings.database_url, settings.statement_timeout_ms)
    register_business(registry, BusinessService(settings, layer, db, Knowledge(layer)))
    resources.register_resources(registry)
    return App(settings=settings, registry=registry, dispatcher=Dispatcher(registry), audit=audit, db=db, layer=layer)
