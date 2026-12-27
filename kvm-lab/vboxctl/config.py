from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path
from typing import Any

from vmctl.config import die, load_config, merge_defaults, validate_config


SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def hostonly_host_ip(cfg: dict[str, Any]) -> ipaddress.IPv4Address:
    return ipaddress.ip_address(cfg["network"]["dhcp_start"]) - 1


def load_vbox_config(path: Path) -> dict[str, Any]:
    cfg = load_config(path)
    virtualbox = cfg.get("virtualbox", cfg.get("libvirt", {}))
    if not isinstance(virtualbox, dict):
        die("virtualbox must be a mapping.")

    normalized = dict(cfg)
    normalized["virtualbox"] = dict(virtualbox)
    normalized["libvirt"] = {"base_image": virtualbox.get("base_image")}
    if virtualbox.get("base_image") is not None and not isinstance(
        virtualbox["base_image"], str
    ):
        die("virtualbox.base_image must be a path string.")
    errors = validate_config(normalized)
    errors.extend(validate_vbox_config(normalized))
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        raise SystemExit(1)
    return normalized


def validate_vbox_config(cfg: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    virtualbox = cfg.get("virtualbox", {})
    if not isinstance(virtualbox, dict):
        return ["virtualbox must be a mapping."]

    vm_folder = virtualbox.get("vm_folder")
    if vm_folder is not None and (not isinstance(vm_folder, str) or not vm_folder.strip()):
        errors.append("virtualbox.vm_folder must be a non-empty path string.")
    manage_path = virtualbox.get("manage_path")
    if manage_path is not None and (not isinstance(manage_path, str) or not manage_path.strip()):
        errors.append("virtualbox.manage_path must be a non-empty path string.")
    ostype = virtualbox.get("ostype")
    if ostype is not None and (not isinstance(ostype, str) or not ostype.strip()):
        errors.append("virtualbox.ostype must be a non-empty string.")

    network = cfg.get("network", {})
    if not isinstance(network, dict):
        return errors

    try:
        subnet = ipaddress.ip_network(network.get("subnet", "0.0.0.0/32"), strict=True)
    except (TypeError, ValueError):
        subnet = None

    if subnet is not None and subnet.version != 4:
        errors.append("vboxctl host-only networking supports IPv4 only.")

    try:
        dhcp_start = ipaddress.ip_address(network.get("dhcp_start", "0.0.0.0"))
        dhcp_end = ipaddress.ip_address(network.get("dhcp_end", "0.0.0.0"))
    except (TypeError, ValueError):
        dhcp_start = None
        dhcp_end = None

    host_ip = None
    if (
        subnet is not None
        and subnet.version == 4
        and dhcp_start is not None
        and dhcp_start.version == 4
    ):
        host_ip = ipaddress.ip_address(dhcp_start) - 1
        if host_ip <= subnet.network_address or host_ip >= subnet.broadcast_address:
            errors.append("network.dhcp_start must leave a usable host-only address before it.")
    if (
        subnet is not None
        and dhcp_end is not None
        and dhcp_end.version == subnet.version
        and (dhcp_end <= subnet.network_address or dhcp_end >= subnet.broadcast_address)
    ):
        errors.append("network.dhcp_end must be a usable address in the VirtualBox subnet.")

    vms = cfg.get("vms", [])
    if not isinstance(vms, list):
        vms = []
    for index, raw_vm in enumerate(vms):
        if not isinstance(raw_vm, dict):
            continue
        defaults = cfg.get("defaults", {})
        vm = merge_defaults(raw_vm, defaults if isinstance(defaults, dict) else {})
        name = vm.get("name", f"vms[{index}]")
        if not isinstance(name, str) or not SAFE_NAME.fullmatch(name):
            errors.append(
                f"{name!r} is not a valid VM name; use letters, numbers, '.', '_' or '-'."
            )
        ip = vm.get("ip")
        if not ip:
            continue
        try:
            address = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            continue
        if address.version != 4:
            errors.append(f"{name}.ip must be an IPv4 address.")
            continue
        if subnet is not None and address in {
            subnet.network_address,
            subnet.broadcast_address,
        }:
            errors.append(f"{name}.ip must be a usable address in the VirtualBox subnet.")
        if host_ip is not None and address == host_ip:
            errors.append(f"{name}.ip cannot use the VirtualBox host-only interface address {host_ip}.")
        if (
            dhcp_start is not None
            and dhcp_end is not None
            and int(dhcp_start) <= int(address) <= int(dhcp_end)
        ):
            errors.append(f"{name}.ip {address} overlaps the configured DHCP range.")

    network_name = network.get("name")
    if not isinstance(network_name, str) or not SAFE_NAME.fullmatch(network_name):
        errors.append(
            "network.name must use only letters, numbers, '.', '_' or '-'."
        )
    return errors


def vm_folder(cfg: dict[str, Any]) -> Path:
    configured = cfg["virtualbox"].get("vm_folder", "~/VirtualBox VMs/vboxctl")
    return Path(os.path.expanduser(configured)).resolve()
