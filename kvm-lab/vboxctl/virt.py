from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from vmctl.config import die, stable_mac_address
from vmctl.virt import cloud_init_files, yaml_dump

from .config import hostonly_host_ip, vm_folder


def run_command(command: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        die(f"Unable to run {command[0]}: {exc}")
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        die(f"Command failed ({result.returncode}): {' '.join(command)}\n{detail}")
    return result


def run_vboxmanage(
    cfg: dict[str, Any] | None,
    args: list[str],
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    virtualbox = (cfg or {}).get("virtualbox", {})
    executable = (
        virtualbox.get("manage_path")
        or os.environ.get("VBOXMANAGE")
        or "VBoxManage"
    )
    if not Path(executable).is_file() and shutil.which(executable) is None:
        die("VBoxManage not found. Install Oracle VirtualBox or set virtualbox.manage_path.")
    return run_command([executable, *args], check=check)


def list_vms(cfg: dict[str, Any] | None = None) -> list[dict[str, str]]:
    output = run_vboxmanage(cfg, ["list", "vms", "--long"]).stdout
    sections = re.split(r"(?m)(?=^Name:)", output)
    vms: list[dict[str, str]] = []
    for section in sections:
        name_match = re.search(r'(?m)^Name:\s*"?(.+?)"?\s*$', section)
        if not name_match:
            continue
        fields = {"name": name_match.group(1)}
        for key, pattern in (
            ("state", r"(?m)^State:\s*(.+?)\s*$"),
            ("cpus", r"(?m)^Number of CPUs:\s*(\d+)\s*$"),
            ("memory", r"(?m)^Memory size:\s*(\d+)MB\s*$"),
        ):
            match = re.search(pattern, section)
            if match:
                fields[key] = match.group(1)
        vms.append(fields)
    return vms


def vm_exists(cfg: dict[str, Any], name: str) -> bool:
    return any(vm["name"] == name for vm in list_vms(cfg))


def list_hostonly_networks(
    cfg: dict[str, Any] | None = None,
) -> dict[str, dict[str, str]]:
    output = run_vboxmanage(cfg, ["list", "hostonlynets", "--long"]).stdout
    networks: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in output.splitlines() + [""]:
        if not line.strip():
            if "name" in current:
                networks[current["name"]] = current
            current = {}
            continue
        name_match = re.match(r"^\s*VBoxNetworkName:\s*(.*?)\s*$", line)
        network_match = re.match(r"^\s*Network:\s*(.*?)\s*$", line)
        ip_match = re.match(r"^\s*IP:\s*(.*?)\s*$", line)
        enabled_match = re.match(r"^\s*Enabled:\s*(.*?)\s*$", line)
        if name_match:
            current["name"] = name_match.group(1)
        elif network_match:
            current["network"] = network_match.group(1)
        elif ip_match:
            current["ip"] = ip_match.group(1)
        elif enabled_match:
            current["enabled"] = enabled_match.group(1)
    return networks


def ensure_network(cfg: dict[str, Any], dry_run: bool = False) -> None:
    network = cfg["network"]
    name = network["name"]
    subnet = str(ipaddress.ip_network(network["subnet"], strict=True))
    subnet_obj = ipaddress.ip_network(subnet)
    host_ip = hostonly_host_ip(cfg)
    existing = list_hostonly_networks(cfg).get(name)
    if existing:
        if (
            existing.get("network")
            and existing["network"] != subnet
        ) or (existing.get("ip") and existing["ip"] != str(host_ip)):
            die(
                f"VirtualBox host-only network {name} already has different "
                "address settings. Remove or reconfigure it before applying."
            )
        print(f"  host-only network {name}: exists ({subnet}, host IP {host_ip})")
    else:
        print(f"  host-only network {name}: create ({subnet}, host IP {host_ip})")
    if not dry_run:
        command = "modify" if existing else "add"
        args = [
            "hostonlynet",
            command,
            f"--name={name}",
            f"--netmask={subnet_obj.netmask}",
            f"--lower-ip={host_ip}",
            f"--upper-ip={network['dhcp_end']}",
            "--enable",
        ]
        run_vboxmanage(cfg, args)

    print(f"  DHCP range: {network['dhcp_start']}-{network['dhcp_end']}")


def network_config(cfg: dict[str, Any], vm: dict[str, Any]) -> dict[str, Any]:
    network = cfg["network"]
    hostonly_mac = stable_mac_address(f"{vm['name']}-hostonly")
    nics: dict[str, Any] = {
        "wan": {
            "match": {
                "macaddress": vm.get("mac_address", stable_mac_address(vm["name"]))
            },
            "dhcp4": True,
        },
        "lan": {
            "match": {"macaddress": hostonly_mac},
            "dhcp4": not bool(vm.get("ip")),
        },
    }
    if not vm.get("ip"):
        nics["lan"]["dhcp4-overrides"] = {"use-routes": False, "use-dns": False}
    if vm.get("ip"):
        prefix = ipaddress.ip_network(network["subnet"], strict=True).prefixlen
        nics["lan"]["addresses"] = [f"{vm['ip']}/{prefix}"]

    if network.get("dns_forwarder") and vm.get("ip") != network["dns_forwarder"]:
        nameservers: dict[str, Any] = {"addresses": [network["dns_forwarder"]]}
        if network.get("dns_domain"):
            nameservers["search"] = [network["dns_domain"]]
        nics["lan"]["nameservers"] = nameservers
    return {"version": 2, "ethernets": nics}


def create_cloud_init_iso(
    cfg: dict[str, Any],
    vm: dict[str, Any],
    iso_path: Path,
    dry_run: bool = False,
) -> None:
    with tempfile.TemporaryDirectory(prefix=f"vboxctl-{vm['name']}-") as tmp:
        tmp_path = Path(tmp)
        user_data, meta_data = cloud_init_files(vm, tmp_path)
        net_config = tmp_path / "network-config"
        net_config.write_text(yaml_dump(network_config(cfg, vm)), encoding="utf-8")
        if dry_run:
            print(f"  cloud-init ISO {iso_path.name}: create")
            return

        iso_path.parent.mkdir(parents=True, exist_ok=True)
        if shutil.which("cloud-localds"):
            command = [
                "cloud-localds",
                "--network-config",
                str(net_config),
                str(iso_path),
                str(user_data),
                str(meta_data),
            ]
        elif shutil.which("genisoimage"):
            command = [
                "genisoimage",
                "-output",
                str(iso_path),
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                str(user_data),
                str(meta_data),
                str(net_config),
            ]
        elif shutil.which("mkisofs"):
            command = [
                "mkisofs",
                "-output",
                str(iso_path),
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                str(user_data),
                str(meta_data),
                str(net_config),
            ]
        else:
            die("Need cloud-localds, genisoimage, or mkisofs to create cloud-init media.")
        result = run_command(command, check=False)
        if result.returncode:
            die(f"Failed to create cloud-init ISO: {result.stderr.strip()}")


def prepare_base_image(cfg: dict[str, Any]) -> Path:
    source = Path(os.path.expanduser(cfg["virtualbox"]["base_image"])).resolve()
    if not source.is_file():
        die(f"Base image does not exist: {source}")
    if source.suffix.lower() in {".vdi", ".vmdk", ".vhd"}:
        return source

    cache_dir = vm_folder(cfg) / ".vboxctl-cache"
    digest = hashlib.sha256(
        f"{source}|{source.stat().st_size}|{source.stat().st_mtime_ns}".encode("utf-8")
    ).hexdigest()[:16]
    converted = cache_dir / f"{source.stem}-{digest}.vdi"
    if converted.exists():
        return converted

    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        die(
            f"Base image {source.name} is not a VirtualBox disk format. "
            "Install qemu-img to convert qcow2/raw images to VDI."
        )
    cache_dir.mkdir(parents=True, exist_ok=True)
    print(f"  base image: convert {source.name} to VDI")
    result = run_command(
        [qemu_img, "convert", "-p", "-O", "vdi", str(source), str(converted)],
        check=False,
    )
    if result.returncode:
        if converted.exists():
            converted.unlink()
        die(f"qemu-img conversion failed: {result.stderr.strip()}")
    return converted


def disk_capacity_bytes(cfg: dict[str, Any], disk_path: Path) -> int | None:
    output = run_vboxmanage(
        cfg,
        ["showmediuminfo", "disk", str(disk_path)],
    ).stdout
    match = re.search(
        r"(?m)^Capacity:\s*([\d.]+)\s*(KBytes|MBytes|GBytes|TBytes)\s*$",
        output,
    )
    if not match:
        return None
    units = {
        "KBytes": 1024,
        "MBytes": 1024**2,
        "GBytes": 1024**3,
        "TBytes": 1024**4,
    }
    return int(float(match.group(1)) * units[match.group(2)])


def ensure_disk(
    cfg: dict[str, Any],
    vm: dict[str, Any],
    base_image: Path,
    disk_path: Path,
    dry_run: bool = False,
) -> None:
    size_mb = int(float(vm["disk_gb"]) * 1024)
    if disk_path.exists():
        die(f"Disk file already exists but VM is not registered: {disk_path}")
    print(f"  disk {disk_path.name}: clone base image and resize to {vm['disk_gb']} GB")
    if dry_run:
        return
    disk_path.parent.mkdir(parents=True, exist_ok=True)
    run_vboxmanage(
        cfg,
        [
            "clonemedium",
            "disk",
            str(base_image),
            str(disk_path),
            "--format",
            "VDI",
            "--variant",
            "Standard",
        ],
    )
    capacity = disk_capacity_bytes(cfg, disk_path)
    if capacity is None:
        die(f"Could not determine the capacity of cloned disk {disk_path}.")
    requested = size_mb * 1024 * 1024
    if capacity is not None and capacity < requested:
        run_vboxmanage(
            cfg,
            ["modifymedium", "disk", str(disk_path), "--resize", str(size_mb)],
        )
    elif capacity > requested:
        die(
            f"Base image disk is larger than requested size for {vm['name']} "
            f"({vm['disk_gb']} GB); VirtualBox cannot shrink cloned disks."
        )


def ensure_vm(
    cfg: dict[str, Any],
    vm: dict[str, Any],
    dry_run: bool = False,
) -> None:
    name = vm["name"]
    if vm_exists(cfg, name):
        print(f"  VM {name}: exists")
        return

    folder = vm_folder(cfg)
    vm_dir = folder / name
    disk_path = vm_dir / f"{name}.vdi"
    iso_path = vm_dir / f"{name}-seed.iso"
    base_image = prepare_base_image(cfg)
    ensure_disk(cfg, vm, base_image, disk_path, dry_run)
    create_cloud_init_iso(cfg, vm, iso_path, dry_run)
    if dry_run:
        print(f"  VM {name}: define and start")
        return

    folder.mkdir(parents=True, exist_ok=True)
    run_vboxmanage(
        cfg,
        [
            "createvm",
            "--name",
            name,
            f"--basefolder={folder}",
            f"--ostype={cfg['virtualbox'].get('ostype', 'Ubuntu_64')}",
            "--register",
        ],
    )
    mac = vm.get("mac_address", stable_mac_address(name)).replace(":", "")
    run_vboxmanage(
        cfg,
        [
            "modifyvm",
            name,
            f"--memory={int(float(vm['memory_gb']) * 1024)}",
            f"--cpus={int(vm['vcpus'])}",
            "--nic1=nat",
            f"--macaddress1={mac}",
            "--cable-connected1=on",
            "--nic2=hostonlynet",
            f"--hostonlynet2={cfg['network']['name']}",
            f"--macaddress2={stable_mac_address(f'{name}-hostonly').replace(':', '')}",
            "--cable-connected2=on",
            "--boot1=disk",
            "--boot2=dvd",
            "--boot3=none",
            "--boot4=none",
            f"--autostart-enabled={'on' if vm.get('autostart', True) else 'off'}",
            "--graphicscontroller=vmsvga",
        ],
    )
    run_vboxmanage(
        cfg,
        ["storagectl", name, "--name", "SATA", "--add", "sata", "--controller", "IntelAhci"],
    )
    run_vboxmanage(
        cfg,
        [
            "storageattach",
            name,
            "--storagectl",
            "SATA",
            "--port",
            "0",
            "--device",
            "0",
            "--type",
            "hdd",
            "--medium",
            str(disk_path),
        ],
    )
    run_vboxmanage(
        cfg,
        [
            "storageattach",
            name,
            "--storagectl",
            "SATA",
            "--port",
            "1",
            "--device",
            "0",
            "--type",
            "dvddrive",
            "--medium",
            str(iso_path),
        ],
    )
    run_vboxmanage(cfg, ["startvm", name, "--type", "headless"])
    print(f"  VM {name}: started")


def destroy_vm(cfg: dict[str, Any], name: str, dry_run: bool = False) -> None:
    vm = next((item for item in list_vms(cfg) if item["name"] == name), None)
    if vm is None:
        print(f"  VM {name}: absent")
        return
    print(f"  VM {name}: unregister and delete")
    if dry_run:
        return
    state = vm.get("state", "").lower()
    if state.startswith(("running", "paused", "stuck")):
        run_vboxmanage(cfg, ["controlvm", name, "poweroff"])
    elif state.startswith("saved"):
        run_vboxmanage(cfg, ["discardstate", name])
    run_vboxmanage(cfg, ["unregistervm", name, "--delete"])


def destroy_network(cfg: dict[str, Any], dry_run: bool = False) -> None:
    name = cfg["network"]["name"]
    networks = list_hostonly_networks(cfg)
    if name not in networks:
        print(f"  host-only network {name}: absent")
        return
    print(f"  host-only network {name}: remove")
    if dry_run:
        return
    run_vboxmanage(cfg, ["hostonlynet", "remove", f"--name={name}"])


def format_status(cfg: dict[str, Any]) -> None:
    vms = list_vms(cfg)
    if not vms:
        print("No VMs found.")
        return
    print(f"{'NAME':30} {'STATE':20} {'VCPU':>4} {'MEM(MB)':>8}")
    print("-" * 66)
    for vm in sorted(vms, key=lambda item: item["name"]):
        state = vm.get("state", "unknown").split(" (", 1)[0]
        print(
            f"{vm['name']:30} {state:20} "
            f"{vm.get('cpus', '-'):>4} {vm.get('memory', '-'):>8}"
        )
