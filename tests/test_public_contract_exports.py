"""Public import and compatibility guarantees for row-1 SDK contracts."""

from __future__ import annotations

import inspect
import subprocess
import sys
from typing import get_type_hints

import pytest

import kestrel_sdk
import kestrel_sdk.features as feature_contracts
import kestrel_sdk.operator as operator_contracts
import kestrel_sdk.tools as tool_contracts
from kestrel_sdk.features import Feature, HostFeature


OPERATOR_EXPORTS = {
    "ARTIFACT_READ_ACTION",
    "ArtifactAuthorizationAction",
    "ArtifactRecord",
    "CapabilityDescriptor",
    "ExecutionTargetDescriptor",
    "ExecutionTargetReference",
    "ExecutionTargetResolver",
    "ExternalEngineJobLink",
    "ImmutableJSON",
    "JSONScalar",
    "MAX_OPERATOR_CONTEXT_LIFETIME",
    "OperatorAuthorizationError",
    "OperatorContext",
    "RUN_ATTACH_ACTION",
    "RUN_CANCEL_ACTION",
    "RUN_LAUNCH_ACTION",
    "RUN_PAUSE_ACTION",
    "RUN_READ_ACTION",
    "RUN_RESUME_ACTION",
    "RUN_RETRY_ACTION",
    "RunAttempt",
    "RunConflictError",
    "RunControl",
    "RunControlAction",
    "RunLaunch",
    "RunNotFoundError",
    "RunPage",
    "RunQuery",
    "RunRecord",
    "RunService",
    "RunSource",
    "RunStage",
    "RunState",
    "ServiceDescriptor",
    "ServiceReference",
    "ServiceRegistration",
    "ServiceRequirement",
    "ServiceResolver",
    "ServiceScope",
}

TOP_LEVEL_OPERATOR_EXPORTS = OPERATOR_EXPORTS

FEATURE_CONTRIBUTION_EXPORTS = {
    "ContributionContractError",
    "ContributionResult",
    "ContextClauseContributions",
    "ContextClauseRegistration",
    "ContextClauseRenderer",
    "FeatureContributionSet",
    "FeaturePermissionDefaults",
    "PermissionLevel",
    "ServiceContributions",
    "SetupFlow",
    "SetupStep",
    "SetupStepClassification",
    "SetupStepContext",
    "SetupStepContributions",
    "SetupStepRegistration",
    "WaitProviderContributions",
    "WaitProviderRegistration",
    "WorkflowActor",
    "WorkflowContributions",
    "WorkflowRegistration",
    "await_contribution_result",
    "normalize_setup_flow",
    "order_setup_step_registrations",
    "validate_contribution_owner_uniqueness",
    "validate_feature_contributions",
}


def test_operator_package_exports_complete_contract_surface() -> None:
    assert OPERATOR_EXPORTS.issubset(operator_contracts.__all__)
    for name in OPERATOR_EXPORTS:
        assert hasattr(operator_contracts, name), name


def test_top_level_selectively_reexports_canonical_operator_contracts() -> None:
    assert TOP_LEVEL_OPERATOR_EXPORTS.issubset(kestrel_sdk.__all__)
    for name in TOP_LEVEL_OPERATOR_EXPORTS:
        assert getattr(kestrel_sdk, name) is getattr(operator_contracts, name)


def test_feature_package_exports_contribution_contracts() -> None:
    assert FEATURE_CONTRIBUTION_EXPORTS.issubset(feature_contracts.__all__)
    for name in FEATURE_CONTRIBUTION_EXPORTS:
        assert hasattr(feature_contracts, name), name


def test_tools_package_exports_the_one_command_prefix_resolver() -> None:
    """Core imports it from here; dropping it from ``__all__`` must fail (#4308)."""
    assert "resolve_command_prefix" in tool_contracts.__all__
    assert callable(tool_contracts.resolve_command_prefix)


def test_run_contract_surface_has_one_canonical_name_per_model() -> None:
    for redundant_alias in {
        "RunLaunchEnvelope",
        "RunControlRequest",
        "ExternalJobLink",
    }:
        assert redundant_alias not in operator_contracts.__all__
        assert not hasattr(operator_contracts, redundant_alias)


def test_sdk_contract_imports_have_no_runtime_framework_dependency() -> None:
    blocked_roots = {
        "fastapi",
        "kestrel_sovereign",
        "kestrel_workflows",
        "kestrel_talon",
        "kestrel_flight",
        "kestrel_eye",
        "kestrel_feature_workflows",
        "kestrel_feature_talon",
        "kestrel_feature_flight",
        "kestrel_feature_eye",
        "sovereign",
        "workflows",
        "talon",
        "flight",
        "eye",
    }
    script = f"""
import importlib.abc
import sys

blocked = {blocked_roots!r}

class BlockFrameworkImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.', 1)[0] in blocked:
            raise ImportError(f'forbidden framework import: {{fullname}}')
        return None

sys.meta_path.insert(0, BlockFrameworkImports())
import kestrel_sdk
import kestrel_sdk.features
import kestrel_sdk.operator
assert blocked.isdisjoint(sys.modules)
assert 'kestrel_sdk.features.contributions' not in sys.modules

import inspect
from typing import get_type_hints
from kestrel_sdk.features import Feature, HostFeature

methods = (
    'get_service_registrations',
    'get_wait_provider_registrations',
    'get_workflow_registrations',
    'get_feature_permission_defaults',
    'get_setup_step_registrations',
    'get_context_clause_registrations',
)
for cls in (Feature, HostFeature):
    for name in methods:
        method = getattr(cls, name)
        assert get_type_hints(method)['return'] is not None
        assert inspect.signature(method, eval_str=True).return_annotation is not None
assert 'kestrel_sdk.features.contributions' in sys.modules
assert blocked.isdisjoint(sys.modules)
"""

    subprocess.run([sys.executable, "-c", script], check=True)


def test_feature_base_modules_do_not_runtime_import_contribution_models() -> None:
    script = """
import importlib.abc
import sys

class BlockContributionImport(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'kestrel_sdk.features.contributions':
            raise ImportError('base class imported contribution models at runtime')
        return None

sys.meta_path.insert(0, BlockContributionImport())
import kestrel_sdk.features.base
import kestrel_sdk.features.host_base
assert 'kestrel_sdk.features.contributions' not in sys.modules
"""

    subprocess.run([sys.executable, "-c", script], check=True)


def test_historic_base_module_ui_annotation_resolves_at_runtime() -> None:
    from kestrel_sdk.features.base import UIContributions as FeatureUIContributions
    from kestrel_sdk.features.host_base import UIContributions as HostUIContributions

    assert FeatureUIContributions is feature_contracts.UIContributions
    assert HostUIContributions is feature_contracts.UIContributions
    assert get_type_hints(Feature.get_ui_contributions)["return"] == (
        feature_contracts.UIContributions | None
    )
    assert get_type_hints(HostFeature.get_ui_contributions)["return"] == (
        feature_contracts.UIContributions | None
    )


def test_all_contribution_method_annotations_resolve_without_extra_globals() -> None:
    expected = {
        "get_service_registrations": feature_contracts.ServiceContributions,
        "get_wait_provider_registrations": (
            feature_contracts.WaitProviderContributions
        ),
        "get_workflow_registrations": feature_contracts.WorkflowContributions,
        "get_feature_permission_defaults": (
            feature_contracts.FeaturePermissionDefaults | None
        ),
        "get_setup_step_registrations": feature_contracts.SetupStepContributions,
        "get_context_clause_registrations": (
            feature_contracts.ContextClauseContributions
        ),
    }

    for feature_class in (Feature, HostFeature):
        for method_name, expected_return in expected.items():
            method = getattr(feature_class, method_name)
            assert get_type_hints(method)["return"] == expected_return
            assert (
                inspect.signature(method, eval_str=True).return_annotation
                == expected_return
            )


class _LegacyFeature(Feature):
    """Fixture using only the Feature contract that predates row 1."""

    async def initialize(self) -> None:
        pass

    @property
    def tool_description(self) -> str:
        return "legacy fixture"

    def get_permission_defaults(self):
        return "legacy permission API"

    def get_setup_steps(self):
        return ["legacy setup API"]


class _LegacyHostFeature(HostFeature):
    """Fixture using only the HostFeature contract that predates row 1."""

    async def on_host_start(self, ctx) -> None:
        ctx.append("started")

    async def on_host_stop(self, ctx) -> None:
        ctx.append("stopped")

    def get_permission_defaults(self):
        return "legacy host permission API"

    def get_setup_steps(self):
        return ["legacy host setup API"]


def test_existing_feature_fixture_works_without_new_overrides() -> None:
    agent = object()
    feature = _LegacyFeature(agent)

    assert feature.agent is agent
    assert feature.get_hooks() == []
    assert feature.get_router() is None
    assert feature.get_ui_contributions() is None
    assert feature.get_service_registrations() == ()
    assert feature.get_wait_provider_registrations() == ()
    assert feature.get_workflow_registrations() == ()
    assert feature.get_feature_permission_defaults() is None
    assert feature.get_setup_step_registrations() == ()
    assert feature.get_context_clause_registrations() == ()
    assert feature.get_permission_defaults() == "legacy permission API"
    assert feature.get_setup_steps() == ["legacy setup API"]


@pytest.mark.asyncio
async def test_existing_feature_context_refresh_preparation_is_noop() -> None:
    """The additive lifecycle hook must not burden existing features."""

    feature = _LegacyFeature(object())

    assert await feature.prepare_context_clause_refresh() is None


@pytest.mark.asyncio
async def test_existing_host_feature_fixture_works_without_new_overrides() -> None:
    feature = _LegacyHostFeature()
    events: list[str] = []

    await feature.on_host_start(events)
    await feature.on_host_stop(events)

    assert events == ["started", "stopped"]
    assert feature.get_router() is None
    assert feature.get_ui_contributions() is None
    assert feature.get_service_registrations() == ()
    assert feature.get_wait_provider_registrations() == ()
    assert feature.get_workflow_registrations() == ()
    assert feature.get_feature_permission_defaults() is None
    assert feature.get_setup_step_registrations() == ()
    assert feature.get_context_clause_registrations() == ()
    assert feature.get_permission_defaults() == "legacy host permission API"
    assert feature.get_setup_steps() == ["legacy host setup API"]
    assert await feature.prepare_context_clause_refresh() is None
