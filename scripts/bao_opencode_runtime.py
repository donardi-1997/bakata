#!/usr/bin/env python3
"""Build/check the isolated BAO OpenCode V1 + OMO project configuration."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "governance" / "opencode" / "agents.v2.json"
OPENCODE_CONFIG = ROOT / "opencode.jsonc"
OMO_CONFIG = ROOT / ".omo" / "omo.jsonc"
MODEL = "openai/gpt-6-luna"
REASONING = "high"
OMO_PROFILE = "bakata-gpt6-luna-high"
OMO_MIGRATION_MARKERS = (
    "2026-08-reasoning-unification",
    "2026-09-category-deep-split",
)

# These IDs and fields are pinned to the locally audited OMO OpenCode plugin
# schema. Update only with a reviewed schema/version change.
OMO_AGENTS = (
    "OpenCode-Builder",
    "atlas",
    "build",
    "explore",
    "hephaestus",
    "librarian",
    "metis",
    "momus",
    "multimodal-looker",
    "oracle",
    "plan",
    "prometheus",
    "sisyphus",
    "sisyphus-junior",
)
OMO_CATEGORIES = (
    "artistry",
    "deep-high",
    "deep-low",
    "quick",
    "ultrabrain",
    "unspecified-high",
    "unspecified-low",
    "visual-engineering",
    "writing",
)
V1_ACTIONS = {"shell": "bash", "subagent": "task"}
GRANULAR_V1_ACTIONS = {
    "read",
    "edit",
    "glob",
    "grep",
    "list",
    "bash",
    "task",
    "external_directory",
    "skill",
    "lsp",
}


def load_source() -> dict:
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    if set(source) != {"$schema", "agents"}:
        raise ValueError("BAO source must remain the reviewed V2 profile file")
    return source["agents"]


def v1_permissions(profile: dict) -> dict:
    """Translate ordered V2 action/resource/effect rules without broadening them."""
    result: OrderedDict[str, object] = OrderedDict()
    for rule in profile["permissions"]:
        action = V1_ACTIONS.get(rule["action"], rule["action"])
        resource = rule["resource"]
        effect = rule["effect"]
        if action == "*":
            if resource != "*":
                raise ValueError("V1 conversion does not support scoped wildcard actions")
            prior = result.get("*")
            if prior is not None and prior != effect:
                raise ValueError("conflicting wildcard permission rules")
            result["*"] = effect
            continue
        if action not in GRANULAR_V1_ACTIONS:
            if resource != "*":
                raise ValueError(f"V1 does not support scoped {action!r} permissions")
            prior = result.get(action)
            if prior is not None and prior != effect:
                raise ValueError(f"conflicting non-granular permission {action!r}")
            result[action] = effect
            continue

        patterns = result.setdefault(action, OrderedDict())
        if not isinstance(patterns, OrderedDict):
            raise ValueError(f"permission {action!r} cannot mix scalar and pattern rules")
        prior = patterns.get(resource)
        if prior is not None and prior != effect:
            raise ValueError(f"conflicting {action!r} rule for {resource!r}")
        patterns[resource] = effect
    return result


def build_opencode_config() -> dict:
    agents = load_source()
    generated = OrderedDict()
    for name, profile in agents.items():
        prompt = profile["system"]
        if name == "bakata-director":
            prompt += (
                "\n\nLímite operativo: coordina como máximo dos especialistas activos "
                "a la vez (tres agentes en total contando al director). Espera a que "
                "termine una tarea antes de liberar otra plaza. Este límite también "
                "aplica a rondas de delegación."
            )
        generated[name] = {
            "description": profile["description"],
            "mode": profile["mode"],
            "steps": profile["steps"],
            "model": MODEL,
            "variant": REASONING,
            "reasoningEffort": REASONING,
            # V1 uses prompt/permission, not system/permissions.
            "prompt": prompt,
            "permission": v1_permissions(profile),
        }
    return {
        "$schema": "https://opencode.ai/config.json",
        # V1's singular key is intentional for the installed 1.18.30 runtime.
        # The coordinator is selectable but does not replace the user's default.
        "agent": generated,
    }


def omo_agent_route() -> dict:
    # OMO materializes sequential agent model chains and drops the scalar
    # variant. Encode HIGH as a model suffix too; the delegate resolver parses
    # it back into the requested variant. The singleton chain replaces any
    # existing global chain without modifying the global file.
    return {
        "model": MODEL,
        "variant": REASONING,
        "models": [{"model": f"{MODEL}:{REASONING}", "reasoning": REASONING}],
    }


def omo_category_route() -> dict:
    return {
        "model": MODEL,
        "variant": REASONING,
        "models": [{"model": MODEL, "reasoning": REASONING}],
    }


def build_omo_config() -> dict:
    profile = {
        "agents": {name: omo_agent_route() for name in OMO_AGENTS},
        "categories": {name: omo_category_route() for name in OMO_CATEGORIES},
        # OpenCode plugin settings belong in the profile harness block.
        "[opencode]": {
            "model_fallback": False,
            "background_task": {
                "defaultConcurrency": 2,
                "providerConcurrency": {"openai": 2},
                "modelConcurrency": {MODEL: 2},
                "maxDepth": 1,
                "maxLiveDescendantsPerRoot": 2,
            },
            "team_mode": {"enabled": False},
        },
    }
    return {
        "$schema": (
            "https://raw.githubusercontent.com/code-yeongyu/"
            "oh-my-openagent/dev/assets/omo.schema.json"
        ),
        # Routes already use the canonical forms of these pinned migrations.
        "_migrations": list(OMO_MIGRATION_MARKERS),
        # Project routes live in a selected profile so they can intentionally
        # override pre-existing user-level [opencode] model preferences without
        # modifying that global configuration.
        "profiles": {OMO_PROFILE: profile},
    }


def encoded(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def backup_candidates() -> list[tuple[str, Path]]:
    config_home = Path(
        os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    ) / "opencode"
    candidates = [
        ("project-opencode.jsonc", OPENCODE_CONFIG),
        ("project-omo.jsonc", OMO_CONFIG),
        ("user-opencode.json", config_home / "opencode.json"),
        ("user-opencode.jsonc", config_home / "opencode.jsonc"),
        ("user-omo.json", Path.home() / ".omo" / "omo.json"),
        ("user-omo.jsonc", Path.home() / ".omo" / "omo.jsonc"),
    ]
    for name in ("oh-my-openagent", "oh-my-opencode"):
        for suffix in (".json", ".jsonc"):
            candidates.append((f"user-{name}{suffix}", config_home / f"{name}{suffix}"))
    return candidates


def ensure_project_targets_are_not_symlinks() -> None:
    for path in (OPENCODE_CONFIG, OMO_CONFIG):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError(
                f"refusing symlinked project config path: {path.relative_to(ROOT)}"
            )


def private_backup() -> None:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()))
        base = base / "Temp" / "opencode" / "bakata-private-backups"
    else:
        state_home = Path(
            os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
        )
        base = state_home / "opencode" / "bakata-private-backups"
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = Path(tempfile.mkdtemp(prefix=f"{stamp}-{uuid.uuid4().hex[:8]}-", dir=base))
    if os.name == "nt":
        account = os.environ.get("USERDOMAIN", os.environ.get("COMPUTERNAME", "")) + "\\"
        account += os.environ.get("USERNAME", "")
        if not account.strip("\\"):
            raise RuntimeError("cannot determine current Windows account for private backup ACL")
        result = subprocess.run(
            ["icacls", str(target), "/inheritance:r", "/grant:r", f"{account}:(OI)(CI)F"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise RuntimeError("could not set private backup ACL; config was not changed")
    else:
        target.chmod(0o700)

    copied = 0
    for label, source in backup_candidates():
        if not source.is_file() or source.is_symlink():
            continue
        destination = target / label
        shutil.copy2(source, destination)
        if os.name != "nt":
            destination.chmod(0o600)
        copied += 1
    print(f"Private pre-change backup created outside the repository ({copied} config files).")
    print("Credential stores (auth.json/service.json) are deliberately excluded and untouched.")


def config_targets() -> list[tuple[Path, str]]:
    return [
        (OPENCODE_CONFIG, encoded(build_opencode_config())),
        (OMO_CONFIG, encoded(build_omo_config())),
    ]


def check_files() -> None:
    ensure_project_targets_are_not_symlinks()
    for path, expected in config_targets():
        if not path.is_file():
            raise ValueError(f"missing generated config: {path.relative_to(ROOT)}")
        if path.read_text(encoding="utf-8") != expected:
            raise ValueError(f"generated config differs: {path.relative_to(ROOT)}")
        json.loads(path.read_text(encoding="utf-8"))
    print("Generated V1 OpenCode and OMO project configs match the reviewed profiles.")


def install_files() -> None:
    ensure_project_targets_are_not_symlinks()
    targets = config_targets()
    needed = []
    for path, content in targets:
        if path.exists():
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                raise ValueError(
                    f"refusing to replace existing project config: {path.relative_to(ROOT)}"
                )
        else:
            needed.append((path, content))
    if not needed:
        print("BAO project configuration is already installed; nothing changed.")
        return

    private_backup()
    created: list[Path] = []
    temporaries: list[Path] = []
    try:
        for path, content in needed:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + f".tmp-{uuid.uuid4().hex[:8]}")
            temporaries.append(temporary)
            temporary.write_text(content, encoding="utf-8", newline="\n")
            temporary.replace(path)
            created.append(path)
    except Exception:
        # Remove only paths created by this invocation after a partial failure.
        for path in created:
            path.unlink(missing_ok=True)
        for path in temporaries:
            path.unlink(missing_ok=True)
        raise
    print("Installed isolated project config: 13 BAO agents and pinned OMO routes.")
    print("No provider request, model inference, credential, global config or MCP change was made.")


def main() -> int:
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="check generated project files")
    actions.add_argument("--install", action="store_true", help="install without overwriting files")
    args = parser.parse_args()
    if args.check:
        check_files()
    else:
        install_files()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as error:
        raise SystemExit(f"BAO OpenCode setup stopped safely: {error}")
