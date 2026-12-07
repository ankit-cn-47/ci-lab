from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

from vmctl.config import stable_mac_address
from vboxctl.config import load_vbox_config, validate_vbox_config
from vboxctl.virt import (
    disk_capacity_bytes,
    ensure_network,
    list_hostonly_networks,
    list_vms,
    network_config,
)


class VirtualBoxConfigTests(unittest.TestCase):
    def test_loads_virtualbox_settings_and_shared_vm_config(self) -> None:
        base_image = Path(__file__).parents[1] / "README.md"
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "lab.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "virtualbox": {
                            "base_image": str(base_image),
                            "vm_folder": tmp,
                        },
                        "network": {
                            "name": "lab-network",
                            "subnet": "192.0.2.0/24",
                            "gateway": "192.0.2.1",
                            "dhcp_start": "192.0.2.100",
                            "dhcp_end": "192.0.2.200",
                        },
                        "defaults": {
                            "vcpus": 2,
                            "memory_gb": 2,
                            "disk_gb": 20,
                        },
                        "vms": [{"name": "lab-ci", "ip": "192.0.2.10"}],
                    }
                ),
                encoding="utf-8",
            )

            config = load_vbox_config(config_path)

        self.assertEqual(config["virtualbox"]["base_image"], str(base_image))

    def test_static_network_config_uses_mac_and_configured_dns(self) -> None:
        config = {
            "network": {
                "subnet": "192.0.2.0/24",
                "gateway": "192.0.2.1",
                "dns_forwarder": "192.0.2.53",
                "dns_domain": "lab.example",
            }
        }
        vm = {
            "name": "lab-ci",
            "ip": "192.0.2.10",
            "mac_address": "52:54:00:00:00:01",
        }

        nics = network_config(config, vm)["ethernets"]
        result = nics["lan"]

        self.assertEqual(
            result["match"]["macaddress"],
            stable_mac_address("lab-ci-hostonly"),
        )
        self.assertFalse(result["dhcp4"])
        self.assertEqual(result["addresses"], ["192.0.2.10/24"])
        self.assertEqual(
            result["nameservers"],
            {"addresses": ["192.0.2.53"], "search": ["lab.example"]},
        )
        self.assertTrue(nics["wan"]["dhcp4"])
        self.assertEqual(
            nics["wan"]["match"]["macaddress"],
            "52:54:00:00:00:01",
        )
        self.assertNotEqual(
            nics["wan"]["match"]["macaddress"],
            result["match"]["macaddress"],
        )

    def test_dynamic_vm_uses_dhcp(self) -> None:
        config = {
            "network": {
                "subnet": "192.0.2.0/24",
                "gateway": "192.0.2.1",
                "dhcp_start": "192.0.2.100",
                "dhcp_end": "192.0.2.200",
            }
        }
        result = network_config(config, {"name": "lab-ci"})["ethernets"]["lan"]
        self.assertTrue(result["dhcp4"])
        self.assertNotIn("addresses", result)

    def test_dns_forwarder_vm_uses_nat_dns_during_first_boot(self) -> None:
        config = {
            "network": {
                "subnet": "192.0.2.0/24",
                "gateway": "192.0.2.1",
                "dns_forwarder": "192.0.2.53",
            }
        }
        nics = network_config(
            config,
            {"name": "lab-dns", "ip": "192.0.2.53"},
        )["ethernets"]
        self.assertNotIn("nameservers", nics["lan"])
        self.assertTrue(nics["wan"]["dhcp4"])

    def test_rejects_static_addresses_inside_dhcp_pool(self) -> None:
        config = {
            "network": {
                "name": "lab-network",
                "subnet": "192.0.2.0/24",
                "gateway": "192.0.2.1",
                "dhcp_start": "192.0.2.100",
                "dhcp_end": "192.0.2.200",
            },
            "vms": [{"name": "lab-ci", "ip": "192.0.2.100"}],
        }
        errors = validate_vbox_config(config)
        self.assertTrue(any("overlaps" in error for error in errors))

    @patch("vboxctl.virt.run_vboxmanage")
    @patch("vboxctl.virt.list_hostonly_networks", return_value={})
    def test_creates_hostonly_network_with_host_ip_before_dhcp_range(
        self,
        _list_networks,
        run_vboxmanage,
    ) -> None:
        config = {
            "network": {
                "name": "lab-network",
                "subnet": "192.0.2.0/24",
                "gateway": "192.0.2.1",
                "dhcp_start": "192.0.2.100",
                "dhcp_end": "192.0.2.200",
            }
        }
        with redirect_stdout(io.StringIO()):
            ensure_network(config)

        self.assertEqual(
            run_vboxmanage.call_args.args[1],
            [
                "hostonlynet",
                "add",
                "--name=lab-network",
                "--netmask=255.255.255.0",
                "--lower-ip=192.0.2.99",
                "--upper-ip=192.0.2.200",
                "--enable",
            ],
        )


class VirtualBoxOutputParsingTests(unittest.TestCase):
    @patch("vboxctl.virt.run_vboxmanage")
    def test_hostonly_network_listing_parses_name_and_cidr(self, run_vboxmanage) -> None:
        run_vboxmanage.return_value.stdout = (
            "VBoxNetworkName:    lab-net\n"
            "IP:             192.0.2.99\n"
            "Network:        192.0.2.0/24\n"
            "Enabled:        Yes\n"
        )
        self.assertEqual(
            list_hostonly_networks({}),
            {
                "lab-net": {
                    "name": "lab-net",
                    "network": "192.0.2.0/24",
                    "ip": "192.0.2.99",
                    "enabled": "Yes",
                }
            },
        )

    @patch("vboxctl.virt.run_vboxmanage")
    def test_vm_listing_parses_power_and_resources(self, run_vboxmanage) -> None:
        run_vboxmanage.return_value.stdout = (
            'Name: "lab-ci"\n'
            "State: running (since 2026-01-01)\n"
            "Number of CPUs: 4\n"
            "Memory size: 5120MB\n"
        )
        self.assertEqual(
            list_vms({}),
            [
                {
                    "name": "lab-ci",
                    "state": "running (since 2026-01-01)",
                    "cpus": "4",
                    "memory": "5120",
                }
            ],
        )

    @patch("vboxctl.virt.run_vboxmanage")
    def test_disk_capacity_parses_mebibytes(self, run_vboxmanage) -> None:
        run_vboxmanage.return_value.stdout = "Capacity: 10 MBytes\n"
        self.assertEqual(disk_capacity_bytes({}, Path("disk.vdi")), 10 * 1024**2)


if __name__ == "__main__":
    unittest.main()
