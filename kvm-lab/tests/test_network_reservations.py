import unittest
from contextlib import redirect_stdout
import io
import tempfile
import xml.etree.ElementTree as ET
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import libvirt
import yaml

import vmctl
from vmctl import cli


class FakeNetwork:
    def __init__(self, xml: str) -> None:
        self.xml = xml
        self.updates: list[tuple[int, int, int, str, int]] = []

    def XMLDesc(self, flags: int) -> str:
        return self.xml

    def isPersistent(self) -> bool:
        return True

    def isActive(self) -> bool:
        return True

    def update(self, command: int, section: int, parent: int, xml: str, flags: int) -> int:
        self.updates.append((command, section, parent, xml, flags))
        root = ET.fromstring(self.xml)
        dhcp = root.find("./ip/dhcp")
        entry = ET.fromstring(xml)
        if command == libvirt.VIR_NETWORK_UPDATE_COMMAND_ADD_LAST:
            dhcp.append(entry)
        elif command == libvirt.VIR_NETWORK_UPDATE_COMMAND_DELETE:
            for host in list(dhcp.findall("host")):
                if (
                    entry.get("mac") and host.get("mac") == entry.get("mac")
                ) or (
                    entry.get("ip") and host.get("ip") == entry.get("ip")
                ):
                    dhcp.remove(host)
        self.xml = ET.tostring(root, encoding="unicode")
        return 0


class FakeNetworkResource:
    def __init__(self, xml: str, active: bool = True, persistent: bool = True) -> None:
        self.xml = xml
        self.active = active
        self.persistent = persistent
        self.autostart = False

    def name(self) -> str:
        return ET.fromstring(self.xml).findtext("name")

    def XMLDesc(self, flags: int) -> str:
        return self.xml

    def isActive(self) -> bool:
        return self.active

    def isPersistent(self) -> bool:
        return self.persistent

    def destroy(self) -> None:
        self.active = False

    def undefine(self) -> None:
        self.persistent = False

    def setAutostart(self, enabled: int) -> None:
        self.autostart = bool(enabled)

    def create(self) -> None:
        self.active = True


class DhcpReservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base_network_xml = (
            "<network><ip><dhcp>"
            "<range start='192.0.2.100' end='192.0.2.200'/>"
            "</dhcp></ip></network>"
        )

    def test_mac_is_stable_and_valid(self) -> None:
        mac = vmctl.stable_mac_address("lab-ci")
        self.assertEqual(mac, vmctl.stable_mac_address("lab-ci"))
        self.assertRegex(mac, r"^52:54:00:[0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2}$")

    def test_missing_vm_check_does_not_use_erroring_name_lookup(self) -> None:
        class FakeDomain:
            def name(self) -> str:
                return "existing-vm"

        class FakeConnection:
            def listAllDomains(self, flags: int) -> list[FakeDomain]:
                return [FakeDomain()]

        conn = FakeConnection()
        self.assertFalse(vmctl.vm_exists(conn, "lab-ci"))
        self.assertTrue(vmctl.vm_exists(conn, "existing-vm"))

    def test_missing_network_check_does_not_use_erroring_name_lookup(self) -> None:
        class FakeNetworkHandle:
            def name(self) -> str:
                return "existing-network"

        class FakeConnection:
            def listAllNetworks(self, flags: int) -> list[FakeNetworkHandle]:
                return [FakeNetworkHandle()]

        conn = FakeConnection()
        self.assertFalse(vmctl.network_exists(conn, "lab-network"))
        self.assertTrue(vmctl.network_exists(conn, "existing-network"))

    def test_network_and_vm_xml_share_reserved_mac(self) -> None:
        config = vmctl.load_config(Path("examples/lab.yaml"))
        vm = vmctl.merge_defaults(config["vms"][0], config["defaults"])
        mac = vmctl.stable_mac_address(vm["name"])
        reservation_xml = ET.fromstring(
            vmctl.network_xml(config, [(vm["name"], mac, vm["ip"])])
        )
        domain_xml = ET.fromstring(
            vmctl.vm_xml(
                {**vm, "mac_address": mac},
                Path("/tmp/disk.qcow2"),
                Path("/tmp/seed.iso"),
                config["network"]["name"],
            )
        )

        self.assertEqual(
            reservation_xml.find("./ip/dhcp/host").get("mac"),
            domain_xml.find("./devices/interface/mac").get("address"),
        )
        self.assertEqual(
            reservation_xml.find("./ip/dhcp/host").get("ip"),
            vm["ip"],
        )

    def test_network_xml_configures_conditional_dns_forwarding(self) -> None:
        config = vmctl.load_config(Path("examples/lab.yaml"))
        network = ET.fromstring(vmctl.network_xml(config, []))

        self.assertEqual(
            network.find("./domain").get("name"),
            "lab.home.arpa",
        )
        self.assertEqual(
            network.find("./dns/forwarder").attrib,
            {"domain": "lab.home.arpa", "addr": "10.10.10.2"},
        )

    def test_network_xml_uses_unique_bridge_names(self) -> None:
        first = vmctl.load_config(Path("examples/lab.yaml"))
        second = vmctl.load_config(Path("examples/lab2.yml"))

        first_bridge = ET.fromstring(vmctl.network_xml(first, [])).find(
            "./bridge"
        ).get("name")
        second_bridge = ET.fromstring(vmctl.network_xml(second, [])).find(
            "./bridge"
        ).get("name")

        self.assertNotEqual(first_bridge, second_bridge)
        self.assertLessEqual(len(first_bridge), 15)
        self.assertLessEqual(len(second_bridge), 15)

    def test_remove_dhcp_reservation_deletes_matching_mac(self) -> None:
        network = FakeNetwork(
            "<network><ip><dhcp>"
            "<host mac='52:54:00:01:bc:d8' ip='10.10.10.40'/>"
            "<host mac='52:54:00:90:5c:47' ip='10.10.10.10'/>"
            "</dhcp></ip></network>"
        )

        with redirect_stdout(io.StringIO()):
            removed = vmctl.remove_dhcp_reservation(
                network,
                "lab-scanner",
                "52:54:00:01:bc:d8",
            )

        self.assertTrue(removed)
        hosts = ET.fromstring(network.xml).findall("./ip/dhcp/host")
        self.assertEqual(
            [host.get("mac") for host in hosts],
            ["52:54:00:90:5c:47"],
        )

    def test_remove_dhcp_lease_entries_preserves_other_macs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status_path = Path(tmp) / "network.status"
            status_path.write_text(
                json.dumps(
                    [
                        {"mac-address": "52:54:00:01:bc:d8", "ip-address": "10.10.10.184"},
                        {"mac-address": "52:54:00:90:5c:47", "ip-address": "10.10.10.10"},
                    ]
                ),
                encoding="utf-8",
            )

            removed = vmctl.remove_dhcp_lease_entries(
                status_path,
                "52:54:00:01:bc:d8",
            )

            self.assertEqual(removed, 1)
            entries = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [entry["mac-address"] for entry in entries],
                ["52:54:00:90:5c:47"],
            )

    def test_delete_parser_accepts_one_vm_name(self) -> None:
        args = cli.build_parser().parse_args(
            ["delete", "examples/lab.yaml", "lab-scanner", "--yes"]
        )

        self.assertEqual(args.config, "examples/lab.yaml")
        self.assertEqual(args.vm_name, "lab-scanner")
        self.assertTrue(args.yes)

    def test_edit_parser_accepts_vm_changes(self) -> None:
        args = cli.build_parser().parse_args(
            [
                "edit",
                "examples/lab.yaml",
                "lab-scanner",
                "--hostname",
                "lab-scanner",
                "--ip",
                "10.10.10.40",
                "--vcpus",
                "6",
                "--memory-gb",
                "10",
                "--disk-gb",
                "120",
                "--yes",
            ]
        )

        self.assertEqual(args.vm_name, "lab-scanner")
        self.assertEqual(args.hostname, "lab-scanner")
        self.assertEqual(args.ip, "10.10.10.40")
        self.assertEqual(args.vcpus, 6)
        self.assertEqual(args.memory_gb, 10.0)
        self.assertEqual(args.disk_gb, 120.0)

    def test_edit_config_file_preserves_comments_and_unrelated_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "lab.yaml"
            config_path.write_text(
                "# keep this comment\n"
                "vms:\n"
                "  - name: lab-scanner\n"
                "    vcpus: 4 # keep this comment\n"
                "    memory_gb: 8\n"
                "    disk_gb: 100\n"
                "    ip: 10.10.10.184\n"
                "    cloud_init:\n"
                "      hostname: lab-sonarqube\n"
                "  - name: lab-ci\n"
                "    vcpus: 4\n",
                encoding="utf-8",
            )

            vmctl.edit_config_file(
                config_path,
                "lab-scanner",
                {
                    "hostname": "lab-scanner",
                    "ip": "10.10.10.40",
                    "vcpus": 6,
                    "memory_gb": 10,
                    "disk_gb": 120,
                },
            )

            text = config_path.read_text(encoding="utf-8")
            self.assertIn("# keep this comment", text)
            self.assertIn("vcpus: 6 # keep this comment", text)
            config = yaml.safe_load(text)
            scanner = config["vms"][0]
            self.assertEqual(scanner["vcpus"], 6)
            self.assertEqual(scanner["memory_gb"], 10)
            self.assertEqual(scanner["disk_gb"], 120)
            self.assertEqual(scanner["ip"], "10.10.10.40")
            self.assertEqual(scanner["cloud_init"]["hostname"], "lab-scanner")

    def test_edit_vm_resources_updates_live_and_persistent_values(self) -> None:
        domain = mock.Mock()
        domain.isActive.return_value = True
        domain.blockInfo.return_value = (100 * 1024 ** 3, 0, 0)

        vmctl.edit_vm_resources(
            domain,
            vcpus=6,
            memory_gb=10,
            disk_gb=120,
        )

        domain.setVcpusFlags.assert_any_call(
            6,
            libvirt.VIR_DOMAIN_VCPU_MAXIMUM | libvirt.VIR_DOMAIN_AFFECT_LIVE,
        )
        domain.setVcpusFlags.assert_any_call(
            6,
            libvirt.VIR_DOMAIN_VCPU_MAXIMUM | libvirt.VIR_DOMAIN_AFFECT_CONFIG,
        )
        domain.setVcpusFlags.assert_any_call(
            6,
            libvirt.VIR_DOMAIN_AFFECT_LIVE | libvirt.VIR_DOMAIN_AFFECT_CONFIG,
        )
        domain.setMemoryFlags.assert_any_call(
            10 * 1024,
            libvirt.VIR_DOMAIN_MEM_MAXIMUM | libvirt.VIR_DOMAIN_AFFECT_LIVE,
        )
        domain.blockResize.assert_called_once_with(
            "vda",
            120 * 1024 ** 3,
            libvirt.VIR_DOMAIN_BLOCK_RESIZE_BYTES,
        )

    def test_delete_cleans_only_selected_vm(self) -> None:
        config = {
            "libvirt": {
                "uri": "qemu:///system",
                "storage_pool": "default",
            },
            "network": {"name": "devops-lab-network"},
            "defaults": {},
            "vms": [
                {"name": "lab-ci", "ip": "10.10.10.10"},
                {"name": "lab-scanner", "ip": "10.10.10.40"},
            ],
        }
        conn = mock.Mock()
        net = mock.Mock()
        conn.networkLookupByName.return_value = net
        pool = mock.Mock()
        args = SimpleNamespace(
            config="examples/lab.yaml",
            vm_name="lab-scanner",
            yes=True,
        )

        with (
            mock.patch.object(cli, "load_config", return_value=config),
            mock.patch.object(cli, "validate_config", return_value=[]),
            mock.patch.object(cli, "connect", return_value=conn),
            mock.patch.object(cli, "existing_vm_mac", return_value="52:54:00:01:bc:d8"),
            mock.patch.object(cli, "storage_pool", return_value=pool),
            mock.patch.object(cli, "pool_path", return_value=Path("/var/lib/libvirt/images")),
            mock.patch.object(cli, "destroy_vm") as destroy_vm,
            mock.patch.object(cli, "network_exists", return_value=True),
            mock.patch.object(cli, "remove_dhcp_reservation") as remove_reservation,
            mock.patch.object(cli, "cleanup_dhcp_lease", return_value=True),
        ):
            with redirect_stdout(io.StringIO()):
                cli.cmd_delete(args)

        destroy_vm.assert_called_once_with(
            conn,
            "lab-scanner",
            Path("/var/lib/libvirt/images"),
        )
        remove_reservation.assert_called_once_with(
            net,
            "lab-scanner",
            "52:54:00:01:bc:d8",
        )
        conn.close.assert_called_once_with()

    def test_existing_network_dns_update_preserves_other_network_settings(self) -> None:
        config = vmctl.load_config(Path("examples/lab.yaml"))
        old_xml = (
            "<network><name>devops-lab-network</name>"
            "<forward mode='nat'/><dns><forwarder addr='192.0.2.53'/>"
            "</dns><ip address='10.10.10.1' prefix='24'>"
            "<dhcp><range start='10.10.10.100' end='10.10.10.200'/>"
            "</dhcp></ip></network>"
        )

        updated_xml, changed = vmctl.reconcile_network_dns_xml(old_xml, config)
        updated = ET.fromstring(updated_xml)
        unchanged_xml, changed_again = vmctl.reconcile_network_dns_xml(updated_xml, config)

        self.assertTrue(changed)
        self.assertFalse(changed_again)
        self.assertEqual(updated.findtext("./name"), "devops-lab-network")
        self.assertEqual(updated.find("./forward").get("mode"), "nat")
        self.assertEqual(updated.find("./ip/dhcp/range").get("start"), "10.10.10.100")
        self.assertEqual(updated.find("./dns/forwarder").get("addr"), "10.10.10.2")
        self.assertEqual(updated.findall("./dns/forwarder")[1].get("addr"), "192.0.2.53")

    def test_apply_redefines_existing_network_for_dns_forwarder(self) -> None:
        config = vmctl.load_config(Path("examples/lab.yaml"))

        class FakeConnection:
            def __init__(self) -> None:
                self.network = FakeNetworkResource(
                    "<network><name>devops-lab-network</name>"
                    "<forward mode='nat'/><ip address='10.10.10.1' prefix='24'/>"
                    "</network>"
                )
                self.redefined: FakeNetworkResource | None = None

            def listAllNetworks(self, flags: int) -> list[FakeNetworkResource]:
                return [self.network]

            def networkLookupByName(self, name: str) -> FakeNetworkResource:
                return self.network

            def networkDefineXML(self, xml: str) -> FakeNetworkResource:
                self.redefined = FakeNetworkResource(xml, active=False, persistent=True)
                self.network = self.redefined
                return self.redefined

        conn = FakeConnection()
        old_network = conn.network
        with redirect_stdout(io.StringIO()):
            vmctl.ensure_network(conn, config, [])

        self.assertFalse(old_network.isActive())
        self.assertIsNotNone(conn.redefined)
        assert conn.redefined is not None
        self.assertTrue(conn.redefined.isActive())
        self.assertTrue(conn.redefined.autostart)
        self.assertEqual(
            ET.fromstring(conn.redefined.XMLDesc(0)).find("./dns/forwarder").get("addr"),
            "10.10.10.2",
        )

    def test_public_key_is_added_to_configured_cloud_init_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "id_ed25519.pub"
            public_key = "ssh-ed25519 AAAATEST ankit@machine"
            key_path.write_text(public_key + "\n", encoding="utf-8")
            vm = {
                "name": "lab-ci",
                "cloud_init": {
                    "username": "lab",
                    "ssh_authorized_keys_file": str(key_path),
                },
            }
            user_data_path, _ = vmctl.cloud_init_files(vm, Path(tmp))
            cloud_config = yaml.safe_load(
                user_data_path.read_text(encoding="utf-8").split("\n", 1)[1]
            )

        lab_user = next(
            user
            for user in cloud_config["users"]
            if isinstance(user, dict) and user.get("name") == "lab"
        )
        self.assertEqual(lab_user["ssh_authorized_keys"], [public_key])
        self.assertNotIn("ssh_authorized_keys", cloud_config)

    def test_reservation_add_is_idempotent(self) -> None:
        net = FakeNetwork(self.base_network_xml)
        reservation = [("lab-ci", "52:54:00:00:00:01", "192.0.2.10")]

        vmctl.reconcile_dhcp_reservations(net, reservation)
        vmctl.reconcile_dhcp_reservations(net, reservation)

        hosts = ET.fromstring(net.xml).findall("./ip/dhcp/host")
        self.assertEqual(len(net.updates), 1)
        self.assertEqual([(host.get("mac"), host.get("ip")) for host in hosts], [
            ("52:54:00:00:00:01", "192.0.2.10")
        ])
        self.assertEqual(
            net.updates[0][4],
            libvirt.VIR_NETWORK_UPDATE_AFFECT_CONFIG
            | libvirt.VIR_NETWORK_UPDATE_AFFECT_LIVE,
        )

    def test_reservation_ip_change_replaces_old_mapping(self) -> None:
        net = FakeNetwork(self.base_network_xml)

        vmctl.reconcile_dhcp_reservations(
            net, [("lab-ci", "52:54:00:00:00:01", "192.0.2.10")]
        )
        vmctl.reconcile_dhcp_reservations(
            net, [("lab-ci", "52:54:00:00:00:01", "192.0.2.11")]
        )

        hosts = ET.fromstring(net.xml).findall("./ip/dhcp/host")
        self.assertEqual([(host.get("mac"), host.get("ip")) for host in hosts], [
            ("52:54:00:00:00:01", "192.0.2.11")
        ])
        self.assertEqual(
            [update[0] for update in net.updates[-2:]],
            [
                libvirt.VIR_NETWORK_UPDATE_COMMAND_DELETE,
                libvirt.VIR_NETWORK_UPDATE_COMMAND_ADD_LAST,
            ],
        )


if __name__ == "__main__":
    unittest.main()
