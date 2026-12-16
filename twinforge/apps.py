"""
apps.py — Representative application topologies.

`ecommerce()` is the 8-service e-commerce application from the TwinForge design:
API Gateway, Auth, Order, Payment, Inventory, PostgreSQL, Redis and Kafka. The
numbers are chosen so that, under the default checkout-heavy workload, the
baseline twin is comfortably healthy (every service well under saturation) —
which means any regression the evaluation detects is caused by the change under
test, not by a mis-tuned baseline.
"""

from __future__ import annotations

from .topology import Dependency, Journey, Service, Topology


def ecommerce() -> Topology:
    t = Topology(name="ecommerce")

    # --- services (capacity = concurrent slots: threads or connections) ---
    t.add_service(Service("api-gateway", kind="gateway", capacity=200,
                          base_service_ms=2.0, service_cv=0.3, error_rate=0.0002,
                          criticality=1.0))
    t.add_service(Service("auth-service", kind="service", capacity=120,
                          base_service_ms=6.0, service_cv=0.4, error_rate=0.0003,
                          criticality=0.8))
    t.add_service(Service("order-service", kind="service", capacity=120,
                          base_service_ms=8.0, service_cv=0.5, error_rate=0.0004,
                          criticality=0.9))
    t.add_service(Service("payment-service", kind="service", capacity=80,
                          base_service_ms=12.0, service_cv=0.6, error_rate=0.0005,
                          criticality=1.0))
    t.add_service(Service("inventory-service", kind="service", capacity=100,
                          base_service_ms=7.0, service_cv=0.5, error_rate=0.0003,
                          criticality=0.7))
    t.add_service(Service("postgres", kind="datastore", capacity=60,
                          base_service_ms=5.0, service_cv=0.7, error_rate=0.0002,
                          criticality=1.0))
    t.add_service(Service("redis", kind="datastore", capacity=150,
                          base_service_ms=1.0, service_cv=0.4, error_rate=0.0001,
                          criticality=0.6))
    t.add_service(Service("kafka", kind="queue", capacity=120,
                          base_service_ms=3.0, service_cv=0.5, error_rate=0.0002,
                          criticality=0.7))

    # --- call edges (fan-out per inbound request) ------------------------
    # Gateway routes to the three app services.
    t.add_dependency(Dependency("api-gateway", "auth-service", 1))
    t.add_dependency(Dependency("api-gateway", "order-service", 1))
    t.add_dependency(Dependency("api-gateway", "inventory-service", 1))

    # Auth checks a session in redis.
    t.add_dependency(Dependency("auth-service", "redis", 1, optional=True))

    # Order persists to postgres and triggers payment.
    t.add_dependency(Dependency("order-service", "postgres", 2))
    t.add_dependency(Dependency("order-service", "payment-service", 1))

    # Payment runs a DB transaction and publishes an event to kafka.
    t.add_dependency(Dependency("payment-service", "postgres", 1))
    t.add_dependency(Dependency("payment-service", "kafka", 1, optional=True))

    # Inventory reads cache (optional) then the store.
    t.add_dependency(Dependency("inventory-service", "redis", 1, optional=True))
    t.add_dependency(Dependency("inventory-service", "postgres", 1))

    # --- representative user journeys ------------------------------------
    # Browse: light, cache-heavy. Checkout: the full payment fan-out.
    t.add_journey(Journey("browse", entry="api-gateway", weight=4.0, timeout_ms=1500))
    t.add_journey(Journey("add-to-cart", entry="api-gateway", weight=3.0, timeout_ms=1500))
    t.add_journey(Journey("checkout", entry="api-gateway", weight=3.0, timeout_ms=2000))
    return t


APPS = {"ecommerce": ecommerce}


def get_app(name: str) -> Topology:
    if name not in APPS:
        raise KeyError(f"unknown app '{name}'. Available: {list(APPS)}")
    return APPS[name]()
