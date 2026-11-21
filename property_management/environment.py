"""Factories for the local property-management task set."""

import json

from tau2.data_model.tasks import Task
from tau2.environment.environment import Environment
from tau2.registry import registry

from .data_model import PropertyDB
from .tools import PropertyTools
from .utils import PROPERTY_DB_PATH, PROPERTY_POLICY_PATH, PROPERTY_TASK_SET_PATH


def get_environment(solo_mode: bool = False) -> Environment:
    if solo_mode:
        raise ValueError("Property maintenance tasks require a caller.")
    return Environment(
        domain_name="property_mgmt",
        policy=PROPERTY_POLICY_PATH.read_text(encoding="utf-8"),
        tools=PropertyTools(PropertyDB.load(PROPERTY_DB_PATH)),
    )


def get_tasks_split() -> dict[str, list[str]]:
    return json.loads(PROPERTY_TASK_SET_PATH.with_name("split_tasks.json").read_text(encoding="utf-8"))


def get_tasks(task_split_name: str | None = "base") -> list[Task]:
    data = json.loads(PROPERTY_TASK_SET_PATH.read_text(encoding="utf-8"))
    tasks = {row["id"]: Task.model_validate(row) for row in data}
    if task_split_name is None:
        return list(tasks.values())
    splits = get_tasks_split()
    if task_split_name not in splits:
        raise ValueError(f"Unknown property task split: {task_split_name}")
    return [tasks[key] for key in splits[task_split_name]]


def register_domain() -> None:
    if "property_mgmt" not in registry.get_domains():
        registry.register_domain(get_environment, "property_mgmt")
        registry.register_tasks(get_tasks, "property_mgmt", get_task_splits=get_tasks_split)
