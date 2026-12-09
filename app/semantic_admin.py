from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

SECTIONS = ("metrics", "derived_metrics", "supporting_measures")


def load_metrics_text(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def validate_metrics_text(content: str) -> list[str]:
    errors: list[str] = []
    try:
        document = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        return [f"YAML 解析失败：{exc}"]
    if not isinstance(document, dict):
        return ["顶层必须是 YAML 对象"]

    if not isinstance(document.get("version"), int):
        errors.append("缺少整数 version")
    dimensions = document.get("dimensions")
    if not isinstance(dimensions, dict) or not dimensions:
        errors.append("dimensions 不能为空")
    else:
        for key, item in dimensions.items():
            if not isinstance(item, dict):
                errors.append(f"dimensions.{key} 必须是对象")
                continue
            if not item.get("table"):
                errors.append(f"dimensions.{key} 缺少 table")
            if not (item.get("key") or item.get("group_by") or item.get("name_column")):
                errors.append(f"dimensions.{key} 缺少 key/group_by/name_column")

    known: set[str] = set()
    for section in SECTIONS:
        items = document.get(section, {})
        if not isinstance(items, dict):
            errors.append(f"{section} 必须是对象")
            continue
        for key, item in items.items():
            known.add(key)
            if not isinstance(item, dict):
                errors.append(f"{section}.{key} 必须是对象")
                continue
            if not item.get("label"):
                errors.append(f"{section}.{key} 缺少 label")
            if not item.get("definition"):
                errors.append(f"{section}.{key} 缺少 definition")
            if not isinstance(item.get("formula"), str) or not item.get("formula").strip():
                errors.append(f"{section}.{key} 缺少 formula")
            tables = item.get("source_tables")
            if not isinstance(tables, list) or not tables:
                errors.append(f"{section}.{key} 缺少 source_tables")
            display_format = item.get("format", "number")
            if display_format not in ("number", "int", "currency", "percent", "text"):
                errors.append(f"{section}.{key} format 不合法：{display_format}")
    if not known:
        errors.append("至少需要一个指标")

    rules = document.get("caliber_rules", {})
    if not isinstance(rules, dict):
        errors.append("caliber_rules 必须是对象")
    else:
        for key in rules:
            if key not in known:
                errors.append(f"caliber_rules.{key} 没有对应的指标")
    return errors[:20]


def save_metrics(settings, content: str) -> dict:
    errors = validate_metrics_text(content)
    if errors:
        raise ValueError("；".join(errors))
    target = Path(settings.metrics_path)
    backup = None
    if target.exists():
        backup_dir = Path(settings.backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = backup_dir / f"metrics-{stamp}.yml"
        backup_path.write_bytes(target.read_bytes())
        backup = str(backup_path)
    fd, temp_path = tempfile.mkstemp(dir=str(target.parent), suffix=".yml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temp_path, target)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return {"path": str(target), "backup": backup}
