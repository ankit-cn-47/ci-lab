#!/usr/bin/env python3
"""Build Ansible inventory from inventory/lab.yml."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("LAB_CONFIG", SCRIPT_DIR / "lab.yml"))
if not CONFIG_PATH.is_absolute():
    CONFIG_PATH = SCRIPT_DIR / CONFIG_PATH
VENV_PYTHON = SCRIPT_DIR.parent / "ansible-venv" / "bin" / "python"


def load_yaml() -> Any:
    try:
        import yaml
    except ImportError:
        if not VENV_PYTHON.exists():
            raise RuntimeError(
                "PyYAML is required. Create ansible-venv and install "
                "ansible-vm-configs/requirements.txt."
            )
        result = subprocess.run(
            [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        sys.stdout.write(result.stdout)
        raise SystemExit(result.returncode)

    with CONFIG_PATH.open(encoding="utf-8") as config_file:
        return yaml.safe_load(config_file)


def require_mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return value


def require_list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return value


def validate(config: dict[str, Any]) -> None:
    if config.get("version") != 1:
        raise ValueError("lab.yml version must be 1")

    for key in (
        "domain",
        "vault_file",
        "dns",
        "ca",
        "role_phases",
        "vms",
        "services",
    ):
        if key not in config:
            raise ValueError(f"lab.yml is missing {key}")

    require_mapping(config["dns"], "dns")
    require_mapping(config["ca"], "ca")
    require_mapping(config["vms"], "vms")
    require_mapping(config["services"], "services")
    require_list(config["role_phases"], "role_phases")

    if not config["dns"].get("ip"):
        raise ValueError("dns.ip is required")
    if not config["dns"].get("host"):
        raise ValueError("dns.host is required")
    if not config["dns"].get("ca_name"):
        raise ValueError("dns.ca_name is required")
    if not config["ca"].get("port"):
        raise ValueError("ca.port is required")
    if not config["ca"].get("root_cert_path"):
        raise ValueError("ca.root_cert_path is required")
    for key in (
        "tls_certificate_validity",
        "tls_certificate_reissue_before",
        "tls_certificate_reissue_before_seconds",
    ):
        if config["ca"].get(key) is None:
            raise ValueError(f"ca.{key} is required")

    vm_names = set(config["vms"])
    for vm_name, vm in config["vms"].items():
        vm = require_mapping(vm, f"vms.{vm_name}")
        require_list(vm.get("groups", []), f"vms.{vm_name}.groups")
        roles = require_list(vm.get("roles", []), f"vms.{vm_name}.roles")
        if vm.get("ip") is None and vm.get("ansible_connection") != "local":
            raise ValueError(
                f"vms.{vm_name}.ip is required unless ansible_connection is local"
            )
        for role_index, role in enumerate(roles):
            role = require_mapping(role, f"vms.{vm_name}.roles[{role_index}]")
            if not role.get("role"):
                raise ValueError(
                    f"vms.{vm_name}.roles[{role_index}].role is required"
                )
            if role.get("phase") not in config["role_phases"]:
                raise ValueError(
                    f"vms.{vm_name}.roles[{role_index}] has an unknown phase"
                )
            require_list(
                role.get("tags", []),
                f"vms.{vm_name}.roles[{role_index}].tags",
            )

    for service_name, service in config["services"].items():
        service = require_mapping(service, f"services.{service_name}")
        if service.get("vm") not in vm_names:
            raise ValueError(
                f"services.{service_name}.vm must name a configured VM"
            )
        if not service.get("name"):
            raise ValueError(f"services.{service_name}.name is required")

    common_roles = require_list(config.get("common_roles", []), "common_roles")
    for role_index, role in enumerate(common_roles):
        role = require_mapping(role, f"common_roles[{role_index}]")
        if not role.get("role"):
            raise ValueError(f"common_roles[{role_index}].role is required")
        if role.get("phase") not in config["role_phases"]:
            raise ValueError(f"common_roles[{role_index}] has an unknown phase")
        require_list(role.get("tags", []), f"common_roles[{role_index}].tags")


def build_inventory(config: dict[str, Any]) -> dict[str, Any]:
    domain = config["domain"]
    dns = config["dns"]
    ca = config["ca"]
    role_phases = config["role_phases"]
    phase_order = {phase: index for index, phase in enumerate(role_phases)}
    vm_defaults = require_mapping(config.get("vm_defaults", {}), "vm_defaults")
    common_roles = config.get("common_roles", [])

    lab_services: dict[str, Any] = {}
    dns_records: list[dict[str, Any]] = []
    seen_dns_records: set[tuple[str, str]] = set()

    def add_dns_record(name: str, ip: str) -> None:
        record_key = (name, ip)
        if record_key not in seen_dns_records:
            seen_dns_records.add(record_key)
            dns_records.append({"name": name, "ip": ip})

    add_dns_record(f"{dns['host']}.{domain}", dns["ip"])
    add_dns_record(f"{dns['ca_name']}.{domain}", dns["ip"])

    for service_name, service in config["services"].items():
        vm = config["vms"][service["vm"]]
        service_domain = f"{service['name']}.{domain}"
        scheme = service.get("scheme", "https")
        port = service.get("port")
        port_text = "" if port in (None, 443) else f":{port}"
        path = service.get("path", "/")
        url = f"{scheme}://{service_domain}{port_text}{path}"
        lab_services[service_name] = {
            **service,
            "domain": service_domain,
            "url": url,
            "ip": vm.get("ip"),
        }
        add_dns_record(service_domain, vm["ip"])

    for vm_name, vm in config["vms"].items():
        if vm.get("ip") and vm.get("dns_name"):
            add_dns_record(f"{vm['dns_name']}.{domain}", vm["ip"])

    hostvars: dict[str, Any] = {}
    group_hosts: dict[str, list[str]] = {}
    vm_hosts: list[str] = []
    hypervisor_hosts: list[str] = []

    for vm_name, vm in config["vms"].items():
        hostvar = {
            **vm_defaults,
            **{key: value for key, value in vm.items() if key not in ("roles", "groups")},
        }
        if vm.get("ip"):
            hostvar["ansible_host"] = vm["ip"]
        roles = [dict(role) for role in common_roles]
        roles.extend(dict(role) for role in vm.get("roles", []))
        roles.sort(key=lambda role: phase_order[role["phase"]])
        hostvar["lab_vm_roles"] = roles
        hostvar["lab_vm_config"] = vm
        hostvar["lab_group_vars_files"] = [
            f"group_vars/{group_name}.yml"
            for group_name in vm.get("groups", [])
            if (SCRIPT_DIR.parent / "group_vars" / f"{group_name}.yml").is_file()
        ]
        hostvar["lab_group_vault_files"] = [
            f"group_vars/{group_name}/vault.yml"
            for group_name in vm.get("groups", [])
            if (
                SCRIPT_DIR.parent
                / "group_vars"
                / group_name
                / "vault.yml"
            ).is_file()
        ]
        hostvars[vm_name] = hostvar

        for group_name in vm.get("groups", []):
            group_hosts.setdefault(group_name, []).append(vm_name)

        if vm.get("ansible_connection") == "local":
            hypervisor_hosts.append(vm_name)
        else:
            vm_hosts.append(vm_name)

    lab_ca_name = f"{dns['ca_name']}.{domain}"
    all_vars = {
        "lab_domain": domain,
        "lab_vault_file": config["vault_file"],
        "lab_dns_ip": dns["ip"],
        "lab_dns_host": dns["host"],
        "lab_dns_name": f"{dns['host']}.{domain}",
        "lab_ca_name": lab_ca_name,
        "lab_ca_url": f"https://{lab_ca_name}:{ca['port']}",
        "lab_ca_root_cert_path": ca["root_cert_path"],
        "step_ca_tls_certificate_validity": ca["tls_certificate_validity"],
        "step_ca_tls_certificate_reissue_before": ca[
            "tls_certificate_reissue_before"
        ],
        "step_ca_tls_certificate_reissue_before_seconds": ca[
            "tls_certificate_reissue_before_seconds"
        ],
        "lab_dns_records": dns_records,
        "lab_services": lab_services,
        "lab_role_phases": role_phases,
        "lab_config": config,
    }

    inventory: dict[str, Any] = {
        "_meta": {"hostvars": hostvars},
        "all": {
            "vars": all_vars,
            "children": ["lab_nodes"],
        },
        "lab_nodes": {
            "children": ["lab_vms", "hypervisor"],
        },
        "lab_vms": {
            "hosts": vm_hosts,
        },
        "hypervisor": {
            "hosts": hypervisor_hosts,
        },
    }

    for group_name, hosts in group_hosts.items():
        inventory[group_name] = {"hosts": hosts}

    return inventory


def main() -> int:
    config = require_mapping(load_yaml(), "lab.yml")
    validate(config)
    inventory = build_inventory(config)

    if "--host" in sys.argv:
        host_index = sys.argv.index("--host")
        host = sys.argv[host_index + 1] if host_index + 1 < len(sys.argv) else ""
        output = inventory["_meta"]["hostvars"].get(host, {})
    else:
        output = inventory

    json.dump(output, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError) as error:
        print(f"lab_inventory.py: {error}", file=sys.stderr)
        raise SystemExit(1)
