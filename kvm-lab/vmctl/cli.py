from __future__ import annotations

import argparse
import ipaddress
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path

try:
    import libvirt
except ImportError:  # pragma: no cover - optional dependency
    libvirt = None

from .config import (
    die,
    edit_config_file,
    load_config,
    merge_defaults,
    require_libvirt,
    stable_mac_address,
    validate_config,
)
from .network import (
    cleanup_dhcp_lease,
    dhcp_reservation_ip,
    ensure_network,
    network_exists,
    reconcile_dhcp_reservations,
    remove_dhcp_reservation,
)
from .virt import (
    connect,
    destroy_vm,
    edit_vm_resources,
    ensure_vm,
    existing_vm_mac,
    find_vm,
    pool_path,
    storage_pool,
    vm_exists,
)


def cmd_validate(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)
    print("Configuration is valid.")


def cmd_plan(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    uri = cfg["libvirt"].get("uri", "qemu:///system")
    conn = connect(uri)
    try:
        print(f"libvirt: {uri}")
        print(f"network: {cfg['network']['name']}")
        pool = storage_pool(conn, cfg["libvirt"].get("storage_pool", "default"))
        print(f"storage: {pool.name()} -> {pool_path(pool)}")
        print("VMs:")
        for raw in cfg["vms"]:
            vm = merge_defaults(raw, cfg.get("defaults", {}))
            state = "exists" if vm_exists(conn, vm["name"]) else "create"
            print(
                f"  {vm['name']}: {state}, "
                f"{vm['vcpus']} vCPU, {vm['memory_gb']} GB RAM, "
                f"{vm['disk_gb']} GB qcow2, IP={vm.get('ip', 'DHCP')}"
            )
    finally:
        conn.close()


def cmd_apply(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    conn = connect(cfg["libvirt"].get("uri", "qemu:///system"))
    try:
        vms = [merge_defaults(raw, cfg.get("defaults", {})) for raw in cfg["vms"]]
        reservations: list[tuple[str, str, str]] = []
        for vm in vms:
            existing_mac = existing_vm_mac(conn, vm["name"], cfg["network"]["name"])
            if vm.get("ip") and vm_exists(conn, vm["name"]) and existing_mac is None:
                die(
                    f"VM {vm['name']} exists but has no interface on network "
                    f"{cfg['network']['name']}; cannot reserve its IP."
                )
            vm["mac_address"] = existing_mac or stable_mac_address(vm["name"])
            if vm.get("ip"):
                reservations.append((vm["name"], vm["mac_address"], str(ipaddress.ip_address(vm["ip"]))))

        print("Network:")
        ensure_network(conn, cfg, reservations)
        print("VMs:")
        for vm in vms:
            ensure_vm(conn, cfg, vm)
        print("Apply complete.")
    finally:
        conn.close()


def cmd_destroy(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    if not args.yes:
        answer = input("Destroy VMs and their disks defined in this config? [y/N] ")
        if answer.lower() != "y":
            print("Cancelled.")
            return

    conn = connect(cfg["libvirt"].get("uri", "qemu:///system"))
    try:
        pool = storage_pool(conn, cfg["libvirt"].get("storage_pool", "default"))
        p = pool_path(pool)
        for raw in cfg["vms"]:
            vm = merge_defaults(raw, cfg.get("defaults", {}))
            destroy_vm(conn, vm["name"], p)

        name = cfg["network"]["name"]
        if network_exists(conn, name):
            net = conn.networkLookupByName(name)
            if net.isActive():
                net.destroy()
            net.undefine()
            print(f"  network {name}: removed")
    finally:
        conn.close()


def cmd_delete(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    raw_vm = next(
        (vm for vm in cfg["vms"] if isinstance(vm, dict) and vm.get("name") == args.vm_name),
        None,
    )
    if raw_vm is None:
        die(f"VM {args.vm_name} is not defined in {args.config}")
    vm = merge_defaults(raw_vm, cfg.get("defaults", {}))

    if not args.yes:
        answer = input(
            f"Delete VM {vm['name']} and its generated disk/seed? [y/N] "
        )
        if answer.lower() != "y":
            print("Cancelled.")
            return

    conn = connect(cfg["libvirt"].get("uri", "qemu:///system"))
    try:
        network_name = cfg["network"]["name"]
        mac = existing_vm_mac(conn, vm["name"], network_name)
        if mac is None:
            mac = stable_mac_address(vm["name"])

        pool = storage_pool(conn, cfg["libvirt"].get("storage_pool", "default"))
        destroy_vm(conn, vm["name"], pool_path(pool))

        if network_exists(conn, network_name):
            net = conn.networkLookupByName(network_name)
            remove_dhcp_reservation(net, vm["name"], mac)
            if cleanup_dhcp_lease(net, mac):
                print(f"  DHCP lease {vm['name']}: removed")
    finally:
        conn.close()


def cmd_edit(args) -> None:
    cfg = load_config(Path(args.config))
    errors = validate_config(cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    raw_vm = next(
        (vm for vm in cfg["vms"] if isinstance(vm, dict) and vm.get("name") == args.vm_name),
        None,
    )
    if raw_vm is None:
        die(f"VM {args.vm_name} is not defined in {args.config}")

    updates = {
        key: value
        for key, value in (
            ("hostname", args.hostname),
            ("ip", args.ip),
            ("vcpus", args.vcpus),
            ("memory_gb", args.memory_gb),
            ("disk_gb", args.disk_gb),
        )
        if value is not None
    }
    if not updates:
        die("Specify at least one of --hostname, --ip, --vcpus, --memory-gb, or --disk-gb.")

    desired_cfg = deepcopy(cfg)
    desired_vm = next(vm for vm in desired_cfg["vms"] if vm["name"] == args.vm_name)
    desired_vm.update(
        {
            key: value
            for key, value in updates.items()
            if key in {"ip", "vcpus", "memory_gb", "disk_gb"}
        }
    )
    if "hostname" in updates:
        desired_vm.setdefault("cloud_init", {})["hostname"] = updates["hostname"]
    errors = validate_config(desired_cfg)
    if errors:
        for e in errors:
            print(f"ERROR: {e}")
        raise SystemExit(1)

    if not args.yes:
        answer = input(f"Edit VM {args.vm_name}? [y/N] ")
        if answer.lower() != "y":
            print("Cancelled.")
            return

    conn = connect(cfg["libvirt"].get("uri", "qemu:///system"))
    try:
        domain = find_vm(conn, args.vm_name)
        if domain is None:
            die(f"VM {args.vm_name} does not exist")

        network_name = cfg["network"]["name"]
        mac = existing_vm_mac(conn, args.vm_name, network_name)
        if mac is None:
            die(f"VM {args.vm_name} has no interface on network {network_name}")

        network = conn.networkLookupByName(network_name)
        old_ip = dhcp_reservation_ip(network, mac)
        current_vm = merge_defaults(raw_vm, cfg.get("defaults", {}))
        old_hostname = current_vm.get("cloud_init", {}).get("hostname", args.vm_name)
        new_hostname = updates.get("hostname")

        if new_hostname and old_hostname != new_hostname:
            if not old_ip:
                die(f"Cannot set hostname because {args.vm_name} has no DHCP reservation.")
            if shutil.which("ssh") is None:
                die("ssh is required to edit the guest hostname.")
            username = current_vm.get("cloud_init", {}).get(
                "username",
                current_vm.get("username", "lab"),
            )
            guest_command = (
                f"sudo hostnamectl set-hostname --static {new_hostname} && "
                f"sudo sed -i 's/{old_hostname}/{new_hostname}/g' /etc/hosts"
            )
            result = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=accept-new",
                    "-o",
                    "ConnectTimeout=10",
                    f"{username}@{old_ip}",
                    guest_command,
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if result.returncode != 0:
                die(f"Unable to set guest hostname: {result.stderr.strip()}")

        edit_vm_resources(
            domain,
            vcpus=updates.get("vcpus"),
            memory_gb=updates.get("memory_gb"),
            disk_gb=updates.get("disk_gb"),
        )

        if "ip" in updates:
            if not old_ip or old_ip != updates["ip"]:
                reconcile_dhcp_reservations(
                    network,
                    [(args.vm_name, mac, updates["ip"])],
                )
                cleanup_dhcp_lease(network, mac)
                domain.reboot()

        edit_config_file(Path(args.config), args.vm_name, updates)
        print(f"  VM {args.vm_name}: edited")
    finally:
        conn.close()


def cmd_status(args) -> None:
    require_libvirt()
    conn = connect(args.uri)
    try:
        domains = conn.listAllDomains(0)
        if not domains:
            print("No VMs found.")
            return

        print(f"{'NAME':30} {'STATE':12} {'VCPU':>4} {'MEM(MB)':>8}")
        print("-" * 60)
        for d in sorted(domains, key=lambda x: x.name()):
            state, maxmem, mem, nrvcpu, cpu = d.info()
            state_map = {
                libvirt.VIR_DOMAIN_RUNNING: "running",
                libvirt.VIR_DOMAIN_BLOCKED: "blocked",
                libvirt.VIR_DOMAIN_PAUSED: "paused",
                libvirt.VIR_DOMAIN_SHUTDOWN: "shutdown",
                libvirt.VIR_DOMAIN_SHUTOFF: "shutoff",
                libvirt.VIR_DOMAIN_CRASHED: "crashed",
            }
            print(f"{d.name():30} {state_map.get(state, str(state)):12} {nrvcpu:4} {mem // 1024:8}")
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Declarative libvirt/KVM VM provisioner")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate")
    p.add_argument("config")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("plan")
    p.add_argument("config")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply")
    p.add_argument("config")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("destroy")
    p.add_argument("config")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_destroy)

    p = sub.add_parser("delete")
    p.add_argument("config")
    p.add_argument("vm_name")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("edit")
    p.add_argument("config")
    p.add_argument("vm_name")
    p.add_argument("--hostname")
    p.add_argument("--ip")
    p.add_argument("--vcpus", type=int)
    p.add_argument("--memory-gb", type=float)
    p.add_argument("--disk-gb", type=float)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("status")
    p.add_argument("--uri", default="qemu:///system")
    p.set_defaults(func=cmd_status)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)
