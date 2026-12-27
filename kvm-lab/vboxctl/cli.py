from __future__ import annotations

import argparse
from pathlib import Path

from vmctl.config import merge_defaults, stable_mac_address

from .config import hostonly_host_ip, load_vbox_config
from .virt import (
    destroy_network,
    destroy_vm,
    ensure_network,
    ensure_vm,
    format_status,
    list_hostonly_networks,
    list_vms,
)


def cmd_validate(args: argparse.Namespace) -> None:
    load_vbox_config(Path(args.config))
    print("Configuration is valid.")


def cmd_plan(args: argparse.Namespace) -> None:
    cfg = load_vbox_config(Path(args.config))
    networks = list_hostonly_networks(cfg)
    vms = {vm["name"]: vm for vm in list_vms(cfg)}
    network = cfg["network"]
    print(f"VirtualBox host-only network: {network['name']} ({network['subnet']})")
    print(f"  state: {'exists' if network['name'] in networks else 'create'}")
    print(
        f"  host IP: {hostonly_host_ip(cfg)}, "
        f"DHCP: {network['dhcp_start']}-{network['dhcp_end']}"
    )
    print("VMs:")
    for raw_vm in cfg["vms"]:
        vm = merge_defaults(raw_vm, cfg.get("defaults", {}))
        existing = vms.get(vm["name"])
        state = existing.get("state", "exists") if existing else "create"
        print(
            f"  {vm['name']}: {state}, {vm['vcpus']} vCPU, "
            f"{vm['memory_gb']} GB RAM, {vm['disk_gb']} GB VDI, "
            f"IP={vm.get('ip', 'DHCP')}"
        )


def cmd_apply(args: argparse.Namespace) -> None:
    cfg = load_vbox_config(Path(args.config))
    print("Network:")
    ensure_network(cfg)
    print("VMs:")
    for raw_vm in cfg["vms"]:
        vm = merge_defaults(raw_vm, cfg.get("defaults", {}))
        vm["mac_address"] = stable_mac_address(vm["name"])
        ensure_vm(cfg, vm)
    print("Apply complete.")


def cmd_destroy(args: argparse.Namespace) -> None:
    cfg = load_vbox_config(Path(args.config))
    if not args.yes:
        answer = input("Destroy configured VMs and their disks/network? [y/N] ")
        if answer.lower() != "y":
            print("Cancelled.")
            return
    for raw_vm in cfg["vms"]:
        vm = merge_defaults(raw_vm, cfg.get("defaults", {}))
        destroy_vm(cfg, vm["name"])
    destroy_network(cfg)


def cmd_status(args: argparse.Namespace) -> None:
    cfg = {"virtualbox": {"manage_path": args.manage_path}} if args.manage_path else None
    format_status(cfg)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Declarative Oracle VirtualBox VM provisioner")
    sub = parser.add_subparsers(dest="command", required=True)

    for command, handler in (
        ("validate", cmd_validate),
        ("plan", cmd_plan),
        ("apply", cmd_apply),
    ):
        command_parser = sub.add_parser(command)
        command_parser.add_argument("config")
        command_parser.set_defaults(func=handler)

    destroy_parser = sub.add_parser("destroy")
    destroy_parser.add_argument("config")
    destroy_parser.add_argument("--yes", action="store_true")
    destroy_parser.set_defaults(func=cmd_destroy)

    status_parser = sub.add_parser("status")
    status_parser.add_argument("--manage-path")
    status_parser.set_defaults(func=cmd_status)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)
