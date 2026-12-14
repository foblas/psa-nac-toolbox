"""Action registry for automatic discovery and lookup."""

from __future__ import annotations

from typing import Type

from nac_manager.actions.base import Action
from nac_manager.shell.command_runner import CommandRunner

_REGISTRY: dict[str, Type[Action]] = {}


def register(cls: Type[Action]) -> Type[Action]:
    _REGISTRY[cls.id] = cls
    return cls


def get_action(action_id: str, runner: CommandRunner) -> Action:
    if action_id not in _REGISTRY:
        raise KeyError(f"Unknown action: {action_id}")
    return _REGISTRY[action_id](runner)


def get_action_class(action_id: str) -> Type[Action]:
    return _REGISTRY[action_id]


def list_actions() -> list[dict[str, str]]:
    result = []
    for aid, cls in sorted(_REGISTRY.items()):
        result.append({
            "id": aid,
            "name": cls.name,
            "description": cls.description,
            "category": cls.category,
            "danger": cls.danger.value,
            "reversibility": cls.reversibility.value,
        })
    return result


def get_categories() -> list[str]:
    cats = sorted({cls.category for cls in _REGISTRY.values()})
    return cats
