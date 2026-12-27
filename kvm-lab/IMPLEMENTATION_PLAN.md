# vmctl: language-independent implementation plan

This document explains how to recreate `vmctl` in another language while keeping its declarative workflow, managed artifacts, and functional divisions. It is an implementation guide, not a line-by-line translation. Use the existing Python implementation and README as the behavioral reference.

## 1. Design reasoning

The tool takes a desired lab description and reconciles a small set of host-managed resources: one libvirt NAT network and a set of VMs. The config is the user's source of desired state, while libvirt is the observed runtime state. The program should make repeated `apply` operations converge on the same result.

Several boundaries follow from that goal:

1. Parse and validate the full desired config before making host changes. Invalid input should fail early with useful field-specific errors.
2. Keep CLI orchestration separate from libvirt, file generation, and config editing. Commands should describe the order of work; lower-level functions should own resource details.
3. Make deterministic artifacts where possible. Stable VM MAC addresses let DHCP reservations and VM interfaces agree across runs; stable bridge names avoid needless network identity changes.
4. Make `plan` and `validate` non-mutating. `apply` should be repeatable. Destructive operations should name their scope and require confirmation unless the caller passes `--yes`.
5. Treat the guest seed ISO as first-boot cloud-init input. Editing a cloud-init setting does not automatically rewrite an already initialized guest; live hostname edits therefore use SSH.
6. Preserve user config formatting when `edit` changes values. A normal parse-and-serialize round trip can remove comments and reorder content, so use a syntax tree with source spans or a round-trip-preserving parser.
7. Separate network reservation lifecycle from VM lifecycle. Apply reconciles requested reservations; deleting a single VM removes its reservation and stale lease; removed config entries are deliberately not silently pruned by apply.

The safety boundary is resource ownership. The tool manages only the network named in the config, VMs named there, and generated disk/seed paths derived from those VM names. Destruction must use these exact managed paths and should not infer broad cleanup from a storage directory scan.

## 2. User-facing behavior to preserve

Implement these commands with matching intent:

| Command | Behavior |
|---|---|
| `validate CONFIG` | Parse and validate config; do not connect to libvirt or change resources. |
| `plan CONFIG` | Validate, connect read-only, report URI, network, storage pool path, VM create/existing status, resources, and IP intent. |
| `apply CONFIG` | Validate; determine stable/existing MACs; reconcile network and DHCP reservations; ensure each VM; close the connection even on failure. |
| `status [--uri URI]` | List all domains, sorted by name, with state, vCPU and memory. |
| `edit CONFIG VM [options]` | Validate proposed config, confirm, update live/persistent VM resources and/or IP reservation and/or guest hostname, then update the YAML values while preserving comments. Disk growth is supported; shrink is rejected. |
| `delete CONFIG VM [--yes]` | Confirm; remove only that VM, its generated disk and seed, its DHCP reservation, and its stale lease. Keep the shared network and config file. |
| `destroy CONFIG [--yes]` | Confirm; remove all configured VMs and their generated artifacts, then remove the named network. |

An explicit error should be raised when an existing VM requiring a reservation has no interface on the configured network. In that case, do not invent a MAC that would disagree with the live VM.

## 3. Config schema and managed files

Accept YAML and JSON. Keep schema names stable across languages:

```yaml
libvirt:
  uri: qemu:///system
  storage_pool: default
  base_image: /var/lib/libvirt/images/ubuntu-cloud.img

network:
  name: devops-lab-network
  subnet: 10.10.10.0/24
  gateway: 10.10.10.1
  dhcp_start: 10.10.10.100
  dhcp_end: 10.10.10.200
  dns_domain: lab.home.arpa       # optional; paired with dns_forwarder
  dns_forwarder: 10.10.10.2       # optional; paired with dns_domain

defaults:
  vcpus: 2
  memory_gb: 2
  disk_gb: 20
  autostart: true

vms:
  - name: lab-ci
    vcpus: 4
    memory_gb: 5
    disk_gb: 80
    ip: 10.10.10.10               # optional; absent means DHCP
    autostart: true
    cloud_init:
      hostname: lab-ci
      username: lab
      ssh_authorized_keys_file: ~/.ssh/id_ed25519.pub
      packages: [qemu-guest-agent]
      runcmd: [systemctl enable --now qemu-guest-agent]
```

Merge global defaults into each VM, then let VM-level fields override them. Validate required top-level mappings, non-empty VM list, unique names, positive resource sizes, valid hostnames, valid subnet/gateway/DHCP bounds, unique and in-subnet VM IPs, and paired/valid DNS settings. Expand `~` for local paths. Read public key files during validation and reject missing or empty files. Never require a private key.

For a VM called `NAME`, the current implementation derives these files in the configured libvirt storage pool:

- `NAME.qcow2`: thin qcow2 disk backed by `libvirt.base_image`, with logical size `disk_gb`.
- `NAME-seed.iso`: NoCloud cloud-init seed ISO, built from generated user-data and meta-data.
- Temporary cloud-init source files are used during seed generation and removed after ISO creation.

The network is a persistent, autostarted libvirt NAT network. Its DHCP reservations map each requested IP to the VM interface MAC. Reservations are not removed merely because a VM disappears from a later config; `delete` owns explicit removal.

## 4. Module boundaries and function responsibilities

Keep approximately these modules, adapted to the target language's conventions:

### `config` — parsing, normalization, validation, local config edit

Port these responsibilities:

- `load_config(path)`: select JSON/YAML parser from extension, return a mapping, and report read/parse errors.
- `merge_defaults(vm, defaults)`: produce normalized per-VM settings without mutating source data.
- `validate_config(config)`: collect errors instead of stopping at the first one. Validation should not require libvirt.
- `stable_mac_address(vm_name)`: hash the name and map it to the locally administered `52:54:00` prefix used by the current tool. Detect collisions across the config.
- `valid_hostname(hostname)`: enforce DNS hostname label and length rules.
- `read_ssh_authorized_keys_file(path)`: expand home directory, return nonblank lines, reject missing/empty input.
- `edit_config_file(path, vm_name, updates)`: locate the configured VM and replace only requested scalar source spans, preserving comments and unrelated text. Hostname maps to `cloud_init.hostname`.
- A small error helper can centralize stderr output and non-zero exits; do not make lower modules print-and-exit if the target language supports typed errors cleanly.

### `network` — network XML and DHCP/DNS reconciliation

- `network_exists(conn, name)`: enumerate networks safely and return a boolean.
- `bridge_name(network_name)`: deterministic short Linux bridge identifier derived from a hash; keep within interface-name length limits.
- `network_xml(config, reservations)`: generate NAT network XML with configured bridge, subnet, gateway, DHCP range, optional conditional DNS forwarding, and initial reservations.
- `reconcile_network_dns_xml(xml, config)`: edit an existing definition while preserving unrelated network settings and DNS forwarders. Return both new XML and whether it changed.
- `reconcile_dhcp_reservations(network, reservations)`: compare current entries; keep exact mappings, remove conflicting MAC/IP entries, then add desired entries. Apply updates to persistent and active definitions where applicable.
- `remove_dhcp_reservation(network, name, mac)`: remove only entries for the selected MAC.
- `dhcp_reservation_ip(network, mac)`: read the current reserved IP for edit workflow.
- `dhcp_status_path(network)`, `remove_dhcp_lease_entries(path, mac)`, `cleanup_dhcp_lease(network, mac)`: locate dnsmasq status from bridge name and remove only the selected MAC's stale lease. If a network restart is needed, ensure it is restarted in a `finally`/defer block.
- `ensure_network(conn, config, reservations)`: create and autostart the network when absent; otherwise reconcile DNS, restarting only when definition-level DNS changes require it, then reconcile reservations.

DNS changes to an existing network may interrupt connectivity because libvirt requires a restart to apply the definition. Report this before performing the restart. Keep existing unrelated settings when updating DNS.

### `virt` — connection, storage, cloud-init, domain operations

- `connect(uri)`: open libvirt connection and provide a clear error on failure.
- `storage_pool(conn, name)` / `pool_path(pool)`: resolve configured storage pool and its filesystem target.
- `run(command)`: invoke host tools without shell interpolation; capture errors and preserve useful stderr.
- `ensure_qcow_disk(base_image, disk_path, size_gb)`: create only when absent with `qemu-img create -f qcow2 -F qcow2 -b BASE SIZEG`; existing disks should not be overwritten.
- `cloud_init_files(vm, output_dir)`: build user-data and meta-data. Support hostname, username, password, inline or file-based SSH keys, packages, `write_files`, and `runcmd`.
- `create_cloud_init_iso(vm, iso_path)`: call `cloud-localds` or equivalent; do not silently report success if the external tool fails.
- `find_vm(conn, name)` / `vm_exists(conn, name)`: use safe enumeration/lookup behavior for absent resources.
- `vm_xml(vm, disk_path, seed_path, network_name)`: define domain memory/vCPU, qcow disk, seed CD-ROM, virtio NIC on the named network with stable MAC, serial/console and guest-agent channel as implemented, and autostart intent.
- `ensure_vm(conn, config, vm)`: if absent, create disk, seed ISO, define/start domain as appropriate; if present, report existing and avoid destructive recreation. Preserve existing MAC supplied by apply.
- `edit_vm_resources(domain, vcpus?, memory_gb?, disk_gb?)`: update live and persistent resource values with correct libvirt flags; reject disk shrink; grow virtual block device when requested. This does not resize guest partitions/filesystems.
- `existing_vm_mac(conn, vm_name, network_name)`: inspect domain interfaces and return MAC only for the configured network.
- `destroy_vm(conn, name, pool_path)`: shut off/undefine the named domain and remove only its known generated disk and seed paths.

### `cli` — argument parsing and use-case orchestration

Each command function should follow a readable sequence: load → validate → confirm if destructive → open connection → perform work → close connection in guaranteed cleanup. Preserve stable command names and options. `apply` is the main coordinator: merge VM defaults, choose existing MAC when present or stable generated MAC for new VM, build reservations, ensure network, then ensure VMs.

### Entry points

Keep a thin executable entry point and package/module entry point. Both should call the same `cli.main`; avoid a second implementation hidden in a wrapper.

## 5. Main data flows

### Apply

1. Load config and collect validation errors.
2. Open configured libvirt URI and find the configured storage pool.
3. Normalize each VM by merging defaults.
4. For each VM, inspect whether it exists and whether it has an interface on the configured network. Reuse that interface MAC; otherwise derive a stable MAC. If an existing VM has a requested IP but lacks that network interface, stop before mutation.
5. Build reservation tuples `(VM name, MAC, canonical IP)` for VMs with an IP.
6. Ensure the network. Existing networks get conditional DNS update and DHCP reservation reconciliation; absent networks are defined with initial reservations.
7. Ensure each VM from its base image, disk, seed and domain definition.
8. Print completion and close the connection in all cases.

### Edit

1. Load and validate current config; find the named VM.
2. Build a proposed config with requested values and validate it too.
3. Require at least one edit option; ask for confirmation unless `--yes`.
4. Find the domain, its configured-network MAC, network and old reservation.
5. If hostname changes, SSH to the old reserved IP using the configured cloud-init username, set static hostname and update `/etc/hosts`. Fail clearly if SSH or a reservation is unavailable.
6. Apply vCPU/memory/disk changes to live and persistent domain state. A disk can only grow.
7. If IP changes, replace reservation, clear stale lease, and reboot the guest to renew DHCP.
8. Update YAML values while retaining comments; close the connection.

The operation spans host state, guest state, and config text, so failures can leave partial progress. Keep errors explicit about which step succeeded/failed. For a more robust future version, stage config edits and write atomically, and consider an operation journal; do not imply cross-system transactions that libvirt and SSH cannot provide.

### Delete and destroy

`delete` resolves one VM from config, confirms, captures its current MAC (falling back to the deterministic MAC only if unavailable), destroys its domain and generated artifacts, removes its reservation and stale lease, then closes the connection. It does not rewrite config.

`destroy` confirms once, resolves the storage pool, destroys each configured VM, then stops and undefines only the configured network. Ensure the order and output make the scope clear.

## 6. Suggested implementation order

1. Define the config schema and command contract before choosing libraries.
2. Implement config loading, defaults, validation, deterministic MAC and hostname/path helpers.
3. Implement pure functions first: bridge-name generation, network XML generation/reconciliation, domain XML generation, and config update planning.
4. Implement libvirt connection/pool wrappers and read-only lookup functions.
5. Implement storage and cloud-init artifact generation. Check external command exit status and use argument arrays, not shell concatenation.
6. Implement network create/update and reservation reconciliation, including active/persistent flags.
7. Implement VM ensure/resource edit/delete and verify managed paths are derived from the expected names.
8. Implement CLI commands in the flow order above; keep cleanup deterministic on errors.
9. Add unit tests around pure functions and fake libvirt resources; add integration checks on a disposable local libvirt network before using a real lab config.
10. Document prerequisites, examples, permissions, backup expectations, command examples and known limitations.

## 7. Verification checklist

Test language-independent behavior, not Python-specific details:

- YAML and JSON load; malformed files and unsupported extensions fail cleanly.
- Defaults merge without mutating input; invalid subnet, out-of-range/duplicate IP, duplicate VM name, invalid resources and missing SSH key are caught.
- Same VM name always yields the same valid MAC; distinct configured names do not collide.
- Generated network and VM definitions use the same MAC and configured address/network; bridge names are valid and stable.
- Reapplying an identical reservation makes no update; changing an IP removes the old mapping and adds the new one; unrelated reservations survive.
- DNS reconciliation is idempotent and preserves unrelated network XML settings/forwarders.
- Existing disks and domains are not overwritten; disk growth works and shrink fails.
- `edit` preserves comments and unrelated lines and maps hostname to cloud-init hostname.
- `delete` touches only the selected VM, disk, seed, reservation and lease; `destroy` scopes to configured VMs/network.
- Connection closure and network restart recovery happen on success and error paths.
- `validate` performs no libvirt connection; `plan` performs no writes; confirmation defaults to cancel.

## 8. Porting choices by language

Use the target language's native YAML/JSON library, libvirt bindings or a small well-contained command adapter, XML parser, and process API. Keep these concepts stable even if types differ: normalized config object, `Reservation(name, mac, ip)`, typed resource errors, pure XML builders, and command-level orchestration. Prefer typed structs/data classes after parsing into a generic tree; this keeps user input errors separate from resource API failures.

For libvirt, direct bindings provide the richest live/persistent update behavior. A `virsh`-based implementation can work but should parse structured XML/JSON output, pass arguments without a shell, and explicitly handle differences between active and persistent definitions. External tools required by current behavior include `qemu-img`, `cloud-localds`, SSH, and libvirt itself.
