"""
TwinForge — a production-grade digital twin for predicting, testing and
preventing infrastructure failures before deployment.

Central research contribution: Dependency-Aware Differential Infrastructure
Verification. See the README for the full design.
"""

from .apps import ecommerce, get_app
from .changes import Change, payment_v2_fixed, payment_v2_regression
from .chaos import (CPUPressure, DependencyOutage, NetworkLatency, PodKill,
                    PoolExhaustion)
from .dependency import blast_radius, plan_experiments
from .differential import SimConfig, SLO, verify
from .gate import GatePolicy, decide
from .pipeline import VerificationRun, verify_change
from .simulator import SimResult, Simulator
from .topology import Dependency, Journey, Service, Topology

__version__ = "1.0.0"

__all__ = [
    "Topology", "Service", "Dependency", "Journey",
    "Simulator", "SimResult",
    "Change", "payment_v2_regression", "payment_v2_fixed",
    "NetworkLatency", "PoolExhaustion", "PodKill", "CPUPressure", "DependencyOutage",
    "blast_radius", "plan_experiments",
    "verify", "SimConfig", "SLO",
    "decide", "GatePolicy",
    "verify_change", "VerificationRun",
    "ecommerce", "get_app",
]
