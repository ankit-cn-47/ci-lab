# vmctl

A small declarative Python tool for provisioning local libvirt/KVM VMs from YAML or JSON.

It creates:

- libvirt VMs
- thin/dynamic qcow2 disks using a base cloud image as a backing file
- a libvirt NAT network
- cloud-init NoCloud seed ISOs
- configurable vCPU/RAM/disk/name/IP
- VM autostart
- idempotent `apply`
- `plan`, `validate`, `status`, `edit`, `delete`, and `destroy`

The intended use is a local enterprise/platform-engineering lab on Linux/Zorin OS.

The same project also provides `vboxctl`, a separate CLI for Oracle VirtualBox.
It uses `VBoxManage` and the same VM/network/cloud-init configuration model.
See [examples/vbox-lab.yaml](examples/vbox-lab.yaml) for a VirtualBox-ready
configuration.

## VirtualBox backend (`vboxctl`)

Install Oracle VirtualBox 7.x and make `VBoxManage` available on `PATH`. Install
`qemu-img` if the base image is qcow2 or raw, and install `cloud-localds`,
`genisoimage`, or `mkisofs` to generate cloud-init seed media. The tool can also
use a VDI, VMDK, or VHD base image directly.

Install the Python dependencies and validate the example:

```bash
uv sync
uv run vboxctl validate examples/vbox-lab.yaml
uv run vboxctl plan examples/vbox-lab.yaml
uv run vboxctl apply examples/vbox-lab.yaml
uv run vboxctl status
```

Before validation, replace the example `virtualbox.base_image` and
`cloud_init.ssh_authorized_keys_file` with paths that exist on your host.

`vboxctl` creates a host-only network for host/guest and guest/guest lab access,
plus a VirtualBox NAT adapter on each VM for outbound access. It creates a
dynamically allocated VDI per VM and a NoCloud seed ISO. Configured VM IPs are
applied by cloud-init inside each guest; the configured DHCP range is used for
VMs without a fixed `ip`. The host-only interface uses the address immediately
before `dhcp_start`; `gateway` is retained for KVM-compatible specs, while the
VirtualBox NAT adapter provides guests' default route. The network's
`dns_forwarder` is sent directly to guests as their DNS resolver, and
`dns_domain` is added as a search suffix. VirtualBox does not provide libvirt's
per-domain DNS forwarding behavior.

Per-VM `autostart` settings configure VirtualBox autostart; the host's
VirtualBox autostart service must also be enabled for automatic boot after a
host restart.

The tool accepts the existing `libvirt.base_image` setting as a fallback, so
the current `examples/lab.yaml` can also be used. For VirtualBox-specific
settings, use `virtualbox.base_image`, `virtualbox.vm_folder`, and optionally
`virtualbox.ostype` or `virtualbox.manage_path`. `destroy` removes the VMs,
their attached disks and seed media, and the configured host-only network; use
`--yes` to skip confirmation.
Converted qcow2/raw base images are cached under `virtualbox.vm_folder/.vboxctl-cache`
and are retained when VMs are destroyed.

KVM support remains available with its platform dependency installed:

```bash
uv sync --extra kvm
```

## 1. Host prerequisites

On Ubuntu/Zorin-like systems:

```bash
sudo apt update
sudo apt install -y \
  qemu-kvm \
  libvirt-daemon-system \
  libvirt-clients \
  libvirt-dev \
  build-essential \
  pkg-config \
  virt-manager \
  qemu-utils \
  cloud-image-utils \
  python3-pip \
  python3-venv
```

Install `uv` if it is not already installed:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then verify:

```bash
uv --version
```

Enable libvirt:

```bash
sudo systemctl enable --now libvirtd
```

Add your user to the libvirt group:

```bash
sudo usermod -aG libvirt "$USER"
```

Log out/in afterwards.

Verify:

```bash
virsh -c qemu:///system list --all
```

## 2. Prepare the Ubuntu cloud image

This tool creates VMs from an Ubuntu cloud image. The Ubuntu Server installer ISO
(`ubuntu-22.04.3-live-server-amd64.iso`) is not used by this workflow.

Download the Ubuntu 24.04 cloud image:

```text
/var/lib/libvirt/images/ubuntu-24.04-server-cloudimg-amd64.img
```

Example:

```bash
sudo wget -O /var/lib/libvirt/images/ubuntu-24.04-server-cloudimg-amd64.img \
  https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
```

Check it:

```bash
qemu-img info /var/lib/libvirt/images/ubuntu-24.04-server-cloudimg-amd64.img
```

The cloud-image path is configurable in the spec under `libvirt.base_image`.
Both `examples/lab.yaml` and `examples/lab.json` include this setting. If you
save the image elsewhere, update that value to its path; `~` is expanded to
your home directory. For example:

```yaml
libvirt:
  base_image: ~/images/noble-server-cloudimg-amd64.img
```

## 3. Create the Python environment

```bash
git clone <your-repository>
cd <project-root>

uv sync --extra kvm
source .venv/bin/activate
```

`uv sync --extra kvm` installs the optional `libvirt-python` binding and PyYAML.
On Debian/Ubuntu/Zorin, the `libvirt-dev`, `build-essential`, and `pkg-config`
packages installed above provide the headers and build tools needed for the
Python binding.

## 4. Validate

```bash
uv run vmctl validate examples/lab.yaml
```

Expected:

```text
Configuration is valid.
```

## 5. Plan

```bash
uv run vmctl plan examples/lab.yaml
```

This does not create anything.

## 6. Apply

Because the default libvirt system connection and storage pool normally require elevated permissions:

```bash
sudo -E env HOME="$HOME" .venv/bin/python vmctl.py apply examples/lab.yaml
```

The tool creates:

```text
devops-lab-network
lab-dns.qcow2
lab-dns-seed.iso
lab-ci.qcow2
lab-ci-seed.iso
lab-harbor.qcow2
lab-harbor-seed.iso
lab-observability.qcow2
lab-observability-seed.iso
lab-sonarqube.qcow2
lab-sonarqube-seed.iso
```

The qcow2 disks use the configured Ubuntu image as a backing file. Their
logical capacities are set in the spec and do not consume the full capacity
immediately.

## 7. Check status

```bash
virsh -c qemu:///system list --all
```

or:

```bash
uv run vmctl status
```

## 8. Destroy

This removes the VMs, their generated qcow2 disks and the lab network:

```bash
sudo -E env HOME="$HOME" .venv/bin/python vmctl.py destroy examples/lab.yaml
```

Use `--yes` to skip the confirmation:

```bash
sudo -E env HOME="$HOME" .venv/bin/python vmctl.py destroy examples/lab.yaml --yes
```

## 9. Delete one VM

To remove one VM from the configuration without deleting the shared network or
other VMs:

```bash
sudo -E env HOME="$HOME" .venv/bin/python vmctl.py delete examples/lab.yaml lab-scanner
```

The command removes the selected VM, its generated qcow2 disk and seed ISO,
its DHCP reservation, and any stale DHCP lease entry for its MAC address. It
does not change the YAML configuration or remove other VMs. Use `--yes` to skip
the confirmation.

## 10. Edit one VM

Edit values in the YAML configuration and reconcile one VM:

```bash
sudo -E env HOME="$HOME" .venv/bin/python vmctl.py edit examples/lab.yaml lab-scanner \
  --hostname lab-scanner \
  --ip 10.10.10.40 \
  --vcpus 4 \
  --memory-gb 8 \
  --disk-gb 100
```

The command updates the YAML file and the selected live/persistent VM:

- `--hostname` changes the guest hostname over SSH.
- `--ip` updates the libvirt DHCP reservation, clears stale DHCP state, and
  reboots the guest to renew its address.
- `--vcpus` and `--memory-gb` update live and persistent domain resources.
- `--disk-gb` can grow the virtual disk; it cannot shrink it.

Use `--yes` to skip confirmation. Resource changes do not resize guest
partitions or filesystems; use the guest's normal filesystem tools for that.

## Configuration

### VM

```yaml
- name: lab-example
  vcpus: 4
  memory_gb: 6
  disk_gb: 100
  ip: 10.10.10.40
  autostart: true
```

### Cloud-init

```yaml
cloud_init:
  hostname: lab-example
  username: lab
  packages:
    - qemu-guest-agent
  runcmd:
    - systemctl enable --now qemu-guest-agent
```

Supported cloud-init fields in v1:

- `hostname`
- `username`
- `password`
- `ssh_authorized_keys`
- `ssh_authorized_keys_file`
- `packages`
- `write_files`
- `runcmd`

For security, prefer SSH keys over passwords.

Example:

```yaml
cloud_init:
  username: lab
  ssh_authorized_keys_file: ~/.ssh/id_ed25519.pub
```

`ssh_authorized_keys_file` reads the public-key text from the specified file
when generating the cloud-init seed. The example uses your local
`~/.ssh/id_ed25519.pub`; make sure this file exists for the user running
`vmctl` (including when using `sudo -E`). Keep the private key
`~/.ssh/id_ed25519` on your client and never put it in the VM configuration.
The key is installed for the configured cloud-init `username`. Changing the
key or username in the spec does not update a VM that has already completed
its first boot; existing guests need an in-guest account update or recreation.

## Networking

The default configuration creates a libvirt NAT network:

```text
10.10.10.0/24
```

with:

```text
gateway:    10.10.10.1
DHCP range: 10.10.10.100-10.10.10.200
```

The example configures these addresses:

```text
DNS:            10.10.10.2
CI:             10.10.10.10
Harbor:         10.10.10.20
Observability:  10.10.10.30
SonarQube:      10.10.10.40
```

During `vmctl apply`, each VM with an `ip` gets a stable MAC address and a
matching libvirt DHCP reservation. The reservation is applied to both the
live network and its persistent definition when the network already exists,
so rerunning `apply` reconciles the configured VM addresses without restarting
the network. VMs continue to use DHCP; Ubuntu receives the reserved address
from libvirt.

The network's `dns_domain` and `dns_forwarder` settings configure libvirt DNS
to forward `lab.home.arpa` queries to the Technitium VM at `10.10.10.2`.
Guests continue using libvirt's DNS proxy, which forwards that internal zone
to Technitium and uses the host's configured upstream DNS for other domains.
When these DNS settings change on an existing network, `vmctl apply` briefly
restarts the network to apply them; guest network connectivity is interrupted
while it is recreated.

Changing a VM's configured IP updates its reservation. Use `vmctl delete` to
remove an individual VM and its reservation. Reservations for VMs removed
from the spec are not automatically deleted by `apply`.

Run `sudo -E env HOME="$HOME" .venv/bin/python vmctl.py apply examples/lab.yaml`
to create or update the network and VMs. Existing VMs keep their current
network MAC address so reservations match their interfaces; newly created VMs
receive a stable generated MAC address.

### Dedicated service VMs

The VM provisioner creates clean Ubuntu guests. Cloud-init creates the `lab`
account, installs its SSH key, and enables the QEMU guest agent; application
stacks and Docker are configured separately by the Ansible project in the
sibling `ansible-vm-configs` directory.

The network is configured to forward `lab.home.arpa` DNS queries to
Technitium at `10.10.10.2`. Until Ansible installs and starts Technitium,
queries for that zone will not resolve. Once it is running, create the
`lab.home.arpa` zone and A records for the lab guests, for example:

| Name | Address |
|---|---|
| `lab-dns.lab.home.arpa` | `10.10.10.2` |
| `lab-ci.lab.home.arpa` | `10.10.10.10` |
| `lab-harbor.lab.home.arpa` | `10.10.10.20` |
| `lab-observability.lab.home.arpa` | `10.10.10.30` |
| `lab-sonarqube.lab.home.arpa` | `10.10.10.40` |

Record creation is intentionally separate from `vmctl apply`; automate it in
Ansible after Technitium is installed and configured. Until those records are
added, libvirt DHCP reservations still provide the addresses, but the names
will not resolve in the `lab.home.arpa` zone.

Configure SonarQube and its database on `lab-sonarqube` through Ansible. Its
assigned address is `10.10.10.40`; the service URL and storage layout depend on
the deployment choices made in those Ansible roles.

Together, the five configured VMs request 28 GB of RAM. Check available host
memory before applying the full spec; adjust per-VM resources if needed.

## Architecture

The intended lab architecture is:

```text
                         Zorin OS
                            |
                         libvirt
                            |
                   lab-network 10.10.10.0/24
                            |
          +-----------------+-----------------+
          |                 |                 |
       CI VM            Harbor VM       Observability VM
       10.10.10.10      10.10.10.20       10.10.10.30
          |                 |                 |
       Gitea/            Registry          Prometheus
       Woodpecker                         Grafana
       Trivy                             Loki
       Semgrep                           Tempo
       Gitleaks                          OTel
          |
          +-------------------+
                              |
                            Kind
                       Kubernetes cluster
                              |
                     Astronomy Shop
                       Argo CD
                       Security
                      AI debugger
```

This separation is intentional: CI, registry and observability represent shared enterprise platform services, while Kind represents an application environment.

## Safety notes

- Do not expose libvirt/KVM management ports to the Internet.
- Do not put passwords in a committed YAML file.
- Use SSH keys for cloud-init.
- The default network is NATed and is suitable for a local lab.
- The tool does not modify your existing VMs unless their names collide with the requested names.
- `destroy` deletes generated VM disks, so review the configuration before running it.

## Roadmap

Potential v2 improvements:

1. Real libvirt DHCP reservations for requested static IPs.
2. Multiple networks per VM.
3. Separate management/application networks.
4. VLAN support.
5. Cloud-init network configuration.
6. VM cloning from arbitrary base images.
7. CPU pinning/NUMA configuration.
8. Memory ballooning.
9. Secure boot/TPM options.
10. Terraform-like state.
11. `diff` and reconciliation.
12. SSH readiness checks.
13. Ansible bootstrap hooks.
14. Kubeadm cluster provisioning.
15. Automated DNS records.
16. Virtual router/firewall VM for network-failure experiments.
