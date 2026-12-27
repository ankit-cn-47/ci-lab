# Ansible VM configuration

This project configures the guests and KVM host created by the separate
`kvm-lab` project. It uses one central YAML file as the lab topology and
configuration source:

- `inventory/lab.yml` defines VMs, IPs, groups, roles, role phases, services,
  DNS names, HTTPS URLs, and CA settings.
- `inventory/lab_inventory.py` converts that file into Ansible inventory JSON.
- `playbooks/site.yml` is a generic dispatcher that runs the roles configured
  for each selected host.
- `roles/<name>/` contains reusable service implementations.
- `group_vars/<group>.yml` contains version and behavior settings for a group.
- `group_vars/<group>/vault.yml` contains encrypted secrets.

The current topology is:

| Host | IP | Configured roles |
|---|---:|---|
| `lab-dns` | `10.10.10.2` | Technitium DNS, Smallstep CA |
| `lab-ci` | `10.10.10.10` | Docker, Gitea, Woodpecker, K3s, Argo CD, Nginx |
| `lab-harbor` | `10.10.10.20` | Docker, Harbor, Nginx |
| `lab-observability` | `10.10.10.30` | Prometheus, Grafana, Elasticsearch, Kibana, Jaeger, Nginx |
| `lab-scanner` | `10.10.10.40` | SonarQube, OWASP ZAP, Trivy, Nginx |
| `kvm-host` | local | Lab DNS client |

Every VM receives the common `ca_trust` role. The KVM host also receives
`ca_trust`.

The generated service URLs are:

| Service | URL |
|---|---|
| Gitea | `https://gitea.lab.home.arpa/` |
| Woodpecker | `https://woodpecker.lab.home.arpa/` |
| Argo CD | `https://argocd.lab.home.arpa/` |
| Harbor | `https://harbor.lab.home.arpa/` |
| SonarQube | `https://sonarqube.lab.home.arpa/` |
| OWASP ZAP | `https://zap.lab.home.arpa/` |
| Trivy reports | `https://trivy.lab.home.arpa/` |
| Prometheus | `https://prometheus.lab.home.arpa/` |
| Grafana | `https://grafana.lab.home.arpa/` |
| Elasticsearch collection endpoint | `https://elasticsearch.lab.home.arpa/` |
| Kibana | `https://kibana.lab.home.arpa/` |
| Jaeger UI | `https://jaeger.lab.home.arpa/` |
| Jaeger OTLP | `https://otlp-jaeger.lab.home.arpa/` |

The service URLs and DNS records are derived from `domain`, `services`, and
the target VM's `ip` in `inventory/lab.yml`. They should not be duplicated in
`group_vars`.

## Successfully tested service versions

The following versions have been tested in the lab2 deployment:

| Service | Tested version | Deployment |
|---|---|---|
| Gitea | `28.1.0` | Native systemd |
| Woodpecker | `3.19.0` | Native systemd |
| Harbor | `2.13.0` | Docker Compose |
| Prometheus | `2.45.3+ds` | Native package |
| Grafana | `11.4.0` | Native package |
| Elasticsearch | `8.17.1` | Native package |
| Kibana | `8.17.1` | Native package |
| SonarQube | `26.12.0.136340` | Native ZIP |
| Java for SonarQube | `21.0.13.1` | OpenJDK 21 |
| OWASP ZAP | `2.16.1` | Native systemd |
| Trivy | `0.77.0` | Native systemd |

SonarQube 26.12 requires Java 21 or Java 25. The native role uses Java 21.

## How the framework works

### Central configuration

`inventory/lab.yml` contains the following sections:

- `domain`: private DNS zone.
- `dns`: DNS host, IP, and CA DNS name.
- `ca`: CA port, root certificate path, and certificate validity policy.
- `role_phases`: deployment order.
- `common_roles`: roles added to every host.
- `vm_defaults`: SSH defaults inherited by VM hosts.
- `vms`: host IP, DNS name, groups, and roles.
- `services`: service name, target VM, scheme, port, and path.

The inventory script derives:

- `lab_domain`, `lab_dns_ip`, `lab_dns_name`, and `lab_ca_url`.
- `lab_dns_records` for VM and service names.
- `lab_services.<name>.domain`, `.url`, and `.ip`.
- `lab_vm_roles` for each host.

The script validates required fields and VM/service references. It exits with
an error instead of producing a partially valid inventory.

### Role dispatch

`playbooks/site.yml` has one play. For every host selected by Ansible, it loops
over `lab_vm_roles` and calls `include_role`.

Roles are sorted by `role_phases`. The current phases are:

1. `bootstrap`: DNS and CA server installation
2. `trust`: CA trust distribution
3. `client`: KVM host DNS client configuration
4. `services`: application and infrastructure services

The common `ca_trust` role is inserted into every host's role list in the
`trust` phase. Host-specific roles are added after it and sorted by phase.

An optional `enabled` expression can skip a role:

```yaml
- role: docker
  phase: services
  tags: [docker]
  enabled: "{{ docker_enabled | default(true) }}"
```

The scanner Docker role uses this mechanism to run only when a scanner
component requests Docker.

### Tags and limits

The `tags` list on a role is applied to every task in that role. The generic
dispatcher is tagged `always`, allowing it to enter the role loop whenever
Ansible runs with `--tags`.

Examples:

```bash
--tags gitea
--tags docker,gitea
--tags certificates,nginx
```

Ansible's normal `--limit` syntax selects hosts before the role loop:

```bash
--limit lab-ci
--limit scanner
--limit lab_vms
--limit lab-ci,lab-harbor
--limit lab_vms:!lab-observability
```

`--limit` and `--tags` can be used together. A role configured for a host is
not run when that host is excluded by `--limit`, or when its tag is not
selected by `--tags`.

## Prerequisites

Run commands from this repository's root.

1. Create the Python environment and install the pinned dependencies:

   ```bash
   python3 -m venv ansible-venv
   ansible-venv/bin/python -m pip install -r requirements.txt
   source ansible-venv/bin/activate
   ```

2. Confirm SSH access to every VM:

   ```bash
   ansible all --list-hosts
   ansible lab_vms -m ansible.builtin.ping
   ```

   `vm_defaults` in `inventory/lab.yml` currently selects the `lab` account
   and `~/.ssh/id_ed25519`. Change those defaults if the lab uses another
   account or key.

3. Confirm the controller can use `sudo` on the targets. The playbook uses
   `become: true`. The KVM host also requires a local sudo password unless
   passwordless sudo is configured.

4. Confirm the project directory is not world-writable:

   ```bash
   stat -c '%A %a %n' . ansible.cfg inventory inventory/lab.yml \
     inventory/lab_inventory.py
   ```

   Ansible ignores `ansible.cfg` from a world-writable project. If the
   filesystem cannot fix the permissions, create a private config and point
   it at the absolute project paths:

   ```bash
   mkdir -p ~/.config/ansible
   cat > ~/.config/ansible/ansible-vm-configs.cfg <<EOF
   [defaults]
   inventory = $(pwd)/inventory/lab_inventory.py
   roles_path = $(pwd)/roles
   interpreter_python = auto_silent
   retry_files_enabled = False

   [ssh_connection]
   pipelining = True
   EOF
   chmod 600 ~/.config/ansible/ansible-vm-configs.cfg
   export ANSIBLE_CONFIG="$HOME/.config/ansible/ansible-vm-configs.cfg"
   ```

## Bootstrap the original `lab.home.arpa` lab

This section is for `inventory/lab.yml` and `kvm-lab/examples/lab.yaml`.
Deploy in dependency order, one VM at a time. The VM provisioner applies every
VM listed in its YAML config; Ansible's `--limit` selects which VM's services
to configure.

### Step 1: Set and apply the VM config

Review guest resources, static IPs, SSH key, and DNS forwarder in
`kvm-lab/examples/lab.yaml`, and make sure `inventory/lab.yml` has matching
host names/IPs and service roles. From the workspace root, validate, plan, and
apply the VM config:

```bash
cd /home/ankit/Desktop/ci-lab
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py validate kvm-lab/examples/lab.yaml
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py plan kvm-lab/examples/lab.yaml
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py apply kvm-lab/examples/lab.yaml
```

`vmctl apply` provisions every VM in the supplied config; it has no VM
selector. To provision a guest separately, supply a VM-specific config that
retains the shared network and contains that VM entry.

Confirm the guests exist before configuring them with Ansible:

```bash
virsh -c qemu:///system list --all
ansible lab_vms -m ansible.builtin.ping
```

### Step 2: Create shared secrets and validate inventory

The DNS and CA roles require three distinct secrets from
`group_vars/all/vault.yml.example`.

```bash
cd /home/ankit/Desktop/ci-lab/ansible-vm-configs
cp group_vars/all/vault.yml.example group_vars/all/vault.yml
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32
```

Put one different generated value in each placeholder:

- `technitium_admin_password`
- `step_ca_key_password`
- `step_ca_provisioner_password`

Then encrypt the file:

```bash
ansible-vault encrypt group_vars/all/vault.yml
```

Keep the Smallstep passwords unchanged after the CA is initialized. The
provisioner password is also used by service certificate clients.

Before the first playbook run, create and encrypt the Vault files for every
VM that will be included in the CA trust run (`lab-ci`, `lab-harbor`,
`lab-observability`, and `lab-scanner`). The site playbook loads each
limited host's Vault files before applying tags. Use the service sections
below for their required variables. For CI, use temporary OAuth client values
until Gitea creates the real OAuth application in Step 5; replace those two
values before deploying Woodpecker in Step 7.

Create the initial CI Vault now so the first CA trust run can load it:

```bash
cp group_vars/ci/vault.yml.example group_vars/ci/vault.yml
openssl rand -hex 32
openssl rand -hex 32
# Fill all four values; use temporary OAuth ID/secret until Gitea setup.
ansible-vault encrypt group_vars/ci/vault.yml
```

Validate the generated inventory and confirm the configured VM roles:

```bash
inventory/lab_inventory.py --list
inventory/lab_inventory.py --host lab-ci
ansible-inventory --graph
ansible-playbook playbooks/site.yml --list-hosts
ansible-playbook playbooks/site.yml --syntax-check
```

The inventory graph should contain `lab_vms`, `lab_nodes`, `hypervisor`, and
the configured groups such as `ci`, `harbor`, `scanner`, and `lab_dns`.

### Step 3: Configure `lab-dns` (DNS and CA)

The DNS and CA services are configured by `inventory/lab.yml` and use the
shared `group_vars/all/vault.yml` secrets. Run DNS, CA, and trust together so
the play reads the CA root from `lab-dns` and distributes it to the VMs:

```bash
ansible-playbook playbooks/site.yml \
  --tags dns,ca,ca_trust \
  --limit lab-dns,lab-ci,lab-harbor,lab-observability,lab-scanner \
  --ask-vault-pass
```

`inventory/lab.yml` assigns `technitium_dns` and `step_ca_server` to
`lab-dns`; the settings are in its `dns`/`ca` sections and the secrets are in
the shared Vault. Verify DNS and CA health:

```bash
dig @10.10.10.2 gitea.lab.home.arpa A +short
curl --fail https://ca.lab.home.arpa:9000/health
```

### Step 4: Configure CA trust on VMs and DNS on KVM host

Configure KVM host DNS/trust in a separate run, including `lab-dns` so the
play can read the CA root again:

```bash
ansible-playbook playbooks/site.yml \
  --tags ca,ca_trust,dns_client \
  --limit lab-dns,kvm-host \
  --ask-vault-pass \
  --ask-become-pass
```

This distributes the CA root to `kvm-host` and configures split DNS for
`lab.home.arpa` there.

### Step 5: Configure `lab-ci` (Gitea, then Woodpecker)

`inventory/lab.yml` assigns Docker, Gitea, Woodpecker, certificate, and Nginx
roles to `lab-ci`. `group_vars/ci.yml` contains versions and service settings.
Gitea needs no CI Vault values for its first deployment.

The CI Vault file must already exist because the site playbook loads it
before applying tags. Create it with temporary OAuth client values and
generated agent/gRPC secrets before the first playbook run. Gitea does not
use those OAuth values during its initial deployment:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,gitea,nginx \
  --limit lab-ci \
  --ask-vault-pass
```

The `nginx` tag also runs `step_ca_client`, which requests the Gitea
certificate. Gitea listens only on loopback behind Nginx.

Complete Gitea's initial browser setup and create the Woodpecker OAuth
application:

1. Open `https://gitea.lab.home.arpa/user/settings/applications`.
2. Create an application named `Woodpecker`.
3. Set the redirect URI to
   `https://woodpecker.lab.home.arpa/authorize`.
4. Copy the client ID and client secret.

### Step 6: Update the CI Vault after Gitea OAuth

After creating the Gitea OAuth application, replace the temporary OAuth
client ID/secret in the existing CI Vault. Keep its generated agent/gRPC
secrets, using Ansible Vault's edit command:

```bash
ansible-vault edit group_vars/ci/vault.yml
```

Set:

- `woodpecker_gitea_client_id`: Gitea OAuth client ID
- `woodpecker_gitea_client_secret`: Gitea OAuth client secret
- `woodpecker_agent_secret`: one generated random value
- `woodpecker_grpc_secret`: a different generated random value

### Step 7: Deploy Woodpecker

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,woodpecker,certificates,nginx \
  --limit lab-ci \
  --ask-vault-pass
```

Woodpecker registration is enabled by `woodpecker_open_registration: true`.
The agent is in the Docker group,
which gives it effective root access to `lab-ci`; only trusted repositories
should be enabled.

Verify both CI URLs before continuing:

```bash
curl --fail --head https://gitea.lab.home.arpa/
curl --fail --head https://woodpecker.lab.home.arpa/
```

### Step 8: Deploy central Argo CD

Argo CD runs on a single-node K3s management cluster on `lab-ci`. The K3s
configuration disables Traefik, ServiceLB, metrics-server, and local-storage.
The role installs Argo CD's standard non-HA manifests, and CI Nginx serves the
UI at `https://argocd.lab.home.arpa/` using a Smallstep certificate.

The `argocd` service entry in the inventory generates its DNS A record. Apply
the DNS role on the DNS VM as well as deploying Argo CD on the CI VM.

For the default lab, update DNS and the KVM host's resolver route:

```bash
ansible-playbook playbooks/site.yml \
  --tags dns,ca,ca_trust,dns_client \
  --limit lab-dns,kvm-host \
  --ask-vault-pass \
  --ask-become-pass
```

For lab2, explicitly select its inventory; this publishes
`argocd.lab2.home.arpa` as `172.30.0.10` and configures the KVM host resolver:

```bash
ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags dns,ca,ca_trust,dns_client \
  --limit lab2-dns,kvm-host \
  --ask-vault-pass \
  --ask-become-pass
```

Confirm the lab2 name resolves before opening the UI:

```bash
dig @172.30.0.2 argocd.lab2.home.arpa A +short
resolvectl query argocd.lab2.home.arpa
```

Deploy the control plane:

For `lab.home.arpa`, the default inventory targets `lab-ci` at `10.10.10.10`:

```bash
ansible-playbook playbooks/site.yml \
  --tags k3s,argocd,certificates,nginx \
  --limit lab-ci \
  --ask-vault-pass
```

For lab2, explicitly select its inventory and host. Without the
`-i inventory/lab2_inventory.py` option, Ansible uses the default lab
inventory and connects to `10.10.10.10` instead of `172.30.0.10`:

```bash
ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags k3s,argocd,certificates,nginx \
  --limit lab2-ci \
  --ask-vault-pass
```

Check the endpoint and get the initial admin password on `lab-ci`:

```bash
curl --fail --head https://argocd.lab.home.arpa/
sudo /usr/local/bin/k3s kubectl -n argocd get secret \
  argocd-initial-admin-secret \
  -o jsonpath='{.data.password}' | base64 --decode
```

For CLI access through Nginx, use:

```bash
argocd login argocd.lab.home.arpa --grpc-web
```

The environment root is not created until the Gitea repository exists. Follow
[`argocd_central/README.md`](../argocd_central/README.md) to create and push
the `central_argo` repository. Before enabling the root, register deployment
clusters in Argo CD as `dev`, `staging`, and `production`, configure trust for
the lab CA, and add read-only repository credentials if the Gitea repo is
private. Then set these values in `group_vars/ci.yml` (replace `<owner>`):

```yaml
argocd_applications_repo_url: https://gitea.lab.home.arpa/<owner>/central_argo.git
argocd_applications_repo_revision: main
argocd_applications_repo_path: apps
```

Rerun the deployment command with `--tags k3s,argocd,certificates,nginx` to
create the root Application. Dev and staging examples auto-sync. Production
examples require a manual sync from the Argo CD UI or CLI.

### Step 9: Configure `lab-observability` (observability services)

`inventory/lab.yml` assigns Prometheus, Grafana, Elasticsearch, Kibana, Jaeger,
certificate, and Nginx roles to this VM. `group_vars/observability.yml`
contains versions, ports, and Jaeger retention. Grafana's admin password is
in `group_vars/observability/vault.yml`. The Nginx role also reads Trivy's
credentials from `group_vars/scanner/vault.yml`, so prepare the scanner Vault
before deploying this VM, even though scanner workloads come later.

Create the scanner Vault and set `sonarqube_db_password` to a value of at
least 2 characters. Generate a separate dedicated password for Trivy's
Elasticsearch basic authentication:

- `trivy_elasticsearch_username`: the basic-auth username, normally `trivy`
- `trivy_elasticsearch_password`: a password of at least 2 characters

Encrypt the scanner Vault:

```bash
cp group_vars/scanner/vault.yml.example group_vars/scanner/vault.yml
openssl rand -hex 32
openssl rand -hex 32
ansible-vault encrypt group_vars/scanner/vault.yml
```

Create and encrypt the observability Vault file:

```bash
cp group_vars/observability/vault.yml.example \
  group_vars/observability/vault.yml
openssl rand -hex 32
```

Set `grafana_admin_password` to the generated value, then encrypt the file:

```bash
ansible-vault encrypt group_vars/observability/vault.yml
```

Deploy the native services on this VM as a collection:

```bash
ansible-playbook playbooks/site.yml \
  --tags jaeger,prometheus,grafana,elasticsearch,kibana,certificates,nginx \
  --limit lab-observability \
  --ask-vault-pass
```

The role configuration uses native systemd services:

- Prometheus listens on loopback port `9090`.
- Grafana listens on loopback port `3000`.
- Elasticsearch listens on loopback port `9200`.
- Kibana listens on loopback port `5601`.
- Jaeger runs natively under systemd with Badger storage at
  `/var/lib/jaeger` and a 30-day trace TTL.

For one backend at a time, use its service tag and add
`certificates,nginx` when you want its HTTPS route updated in the same run:

| Backend | Service tag |
|---|---|
| Prometheus | `prometheus` |
| Grafana | `grafana` |
| Elasticsearch | `elasticsearch` |
| Kibana | `kibana` |
| Jaeger | `jaeger` |

For example, run `--tags jaeger,certificates,nginx --limit lab-observability`.
The collection command above selects all five backend tags together.

Nginx exposes all configured service names on HTTPS:

- `https://prometheus.lab.home.arpa/`
- `https://grafana.lab.home.arpa/`
- `https://elasticsearch.lab.home.arpa/`
- `https://kibana.lab.home.arpa/`
- `https://jaeger.lab.home.arpa/`
- `https://otlp-jaeger.lab.home.arpa/`

The Elasticsearch endpoint is intended for log collection. It uses a
single-node Elasticsearch configuration with security disabled for the
trusted lab network. Put collection clients on the lab network and use the
HTTPS endpoint. Kibana uses the local Elasticsearch endpoint.

Jaeger OTLP/HTTP uses `https://otlp-jaeger.lab.home.arpa/v1/traces`; OTLP/gRPC
uses `otlp-jaeger.lab.home.arpa:443` with TLS. Verify before deploying Trivy:

```bash
curl --fail --head https://jaeger.lab.home.arpa/
curl --fail --head https://grafana.lab.home.arpa/
curl --fail --user 'trivy:<trivy-elasticsearch-password>' \
  https://elasticsearch.lab.home.arpa/
```

### Step 10: Configure `lab-harbor`

`inventory/lab.yml` assigns Docker, Harbor, certificate, and Nginx roles.
`group_vars/harbor.yml` contains the release/checksum and project settings;
`group_vars/harbor/vault.yml` contains the admin password, database password,
and 16-character secret key.

Create and encrypt the Harbor Vault file:

```bash
cp group_vars/harbor/vault.yml.example group_vars/harbor/vault.yml
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 8
```

Set three distinct values:

- `harbor_admin_password`: at least 2 characters
- `harbor_db_password`: at least 2 characters
- `harbor_secret_key`: exactly 16 characters

The generated 64-character values above remain recommended for stronger
secrets. The role only enforces the 2-character minimum for the admin and
database passwords.

```bash
ansible-vault encrypt group_vars/harbor/vault.yml
```

Deploy Harbor:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,harbor,certificates,nginx \
  --limit lab-harbor \
  --ask-vault-pass
```

The Harbor UI and registry endpoint are at `https://harbor.lab.home.arpa/`.
Verify DNS and the API:

```bash
dig @10.10.10.2 harbor.lab.home.arpa A +short
curl --fail https://harbor.lab.home.arpa/api/v2.0/health
```

### Step 11: Configure `lab-scanner`

`inventory/lab.yml` assigns SonarQube, OWASP ZAP, Trivy, certificate, and
Nginx roles. `group_vars/scanner.yml` contains deployment modes, versions,
and endpoints. Its Vault was prepared in Step 9 because the observability
Nginx role also uses the Trivy credentials.

Trivy sends reports to Elasticsearch, so observability must be deployed first.
The observability role uses the Trivy credentials for Nginx basic
authentication on the external Elasticsearch HTTPS endpoint. Kibana connects
to Elasticsearch locally on loopback. Ensure Elasticsearch is healthy first.

The scanner defaults to native SonarQube, OWASP ZAP, and Trivy deployments:

```bash
ansible-playbook playbooks/site.yml \
  --tags sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab-scanner \
  --ask-vault-pass
```

If one or more components are changed to `docker` in
`group_vars/scanner.yml`, include the `docker` tag:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab-scanner \
  --ask-vault-pass
```

The Docker role is enabled only when at least one scanner component requests
Docker. `trivy_elasticsearch_url` must be reachable before the Trivy role
runs.

Verify the scanner endpoints:

```bash
curl --fail https://sonarqube.lab.home.arpa/api/system/status
curl --fail --head https://zap.lab.home.arpa/
curl --fail --head https://trivy.lab.home.arpa/
```

## Extend the lab

### Add a VM

Add an entry under `vms` in `inventory/lab.yml`:

```yaml
vms:
  lab-new:
    ip: 10.10.10.50
    dns_name: lab-new
    groups: [new_service]
    roles:
      - role: docker
        phase: services
        tags: [docker]
      - role: new_service
        phase: services
        tags: [new_service]
```

The host is automatically added to `lab_vms`, `lab_nodes`, and every configured
group. A host with `ansible_connection: local` is placed in `hypervisor`
instead of `lab_vms`.

For a new role, add `roles/new_service/tasks/main.yml` and any defaults,
handlers, templates, or variables needed by that role. Add
`group_vars/new_service.yml` for shared settings.

### Add a service URL

Add a service entry:

```yaml
services:
  new_service:
    name: new-service
    vm: lab-new
    scheme: https
    port: 443
    path: /
```

The inventory script derives:

```text
domain: new-service.lab.home.arpa
url: https://new-service.lab.home.arpa/
ip: 10.10.10.50
```

It also creates a DNS record for `new-service.lab.home.arpa`. Use the values
from roles or group variables:

```yaml
new_service_domain: "{{ lab_services.new_service.domain }}"
new_service_url: "{{ lab_services.new_service.url }}"
```

The `vm` value must name a configured VM. Set `port` for a non-standard port;
the port is omitted from generated URLs when it is `443`.

### Add a role

A role entry has:

```yaml
- role: new_service
  phase: services
  tags: [new_service]
  enabled: "{{ new_service_enabled | default(true) }}"
```

- `role` is the directory name under `roles/`.
- `phase` must exist in `role_phases`.
- `tags` are applied to every task in the role.
- `enabled` is optional and may reference group variables.

No playbook edit is needed for a new VM or role. Update `inventory/lab.yml`,
add the role implementation and group variables, then validate the generated
inventory.

## Validate changes

Run these checks without connecting to a host:

```bash
inventory/lab_inventory.py --list
inventory/lab_inventory.py --host lab-ci
ansible-inventory --graph
ansible-playbook playbooks/site.yml --list-hosts
ansible-playbook playbooks/site.yml --syntax-check
```

For a new VM, verify that it appears in `lab_vms` and every configured group.
For a new service, verify that `lab_services.<name>.domain`, `.url`, and `.ip`
are correct and that the DNS record points to the target VM.

## Lab2 deployment guide and troubleshooting

Lab2 is intentionally separate from the original lab:

- VM provisioner: `kvm-lab/examples/lab2.yml`
- Ansible topology: `inventory/lab2.yml`
- Ansible inventory wrapper: `inventory/lab2_inventory.py`
- Network: `devops-lab2-network`, `172.30.0.0/24`
- DNS zone: `lab2.home.arpa`
- DNS/CA VM: `lab2-dns`, `172.30.0.2`
- CI VM: `lab2-ci`, `172.30.0.10`
- Harbor VM: `lab2-harbor`, `172.30.0.20`
- Observability VM: `lab2-observability`, `172.30.0.30`
- Scanner VM: `lab2-scanner`, `172.30.0.40`

Use `-i inventory/lab2_inventory.py` for every lab2 Ansible command. Do not
use the default `inventory/lab_inventory.py` when configuring lab2.

### Provision the lab2 VMs and prepare shared secrets

`kvm-lab/examples/lab2.yml` is the VM resource/network config. It contains
entries for all five VMs. `inventory/lab2.yml` is the Ansible topology: it
assigns roles, service names, groups, and IPs. Keep each VM name/IP aligned
between the two files. `vmctl apply` has no VM selector and provisions all VMs
listed in the supplied config; use Ansible `--limit` below to configure one
guest at a time.

From the workspace root, validate, plan, and apply the VM config:

```bash
cd /home/ankit/Desktop/ci-lab
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py validate kvm-lab/examples/lab2.yml
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py plan kvm-lab/examples/lab2.yml
sudo -E env HOME="$HOME" python3 kvm-lab/vmctl.py apply kvm-lab/examples/lab2.yml
```

Confirm the five VMs are present and SSH reachable before service deployment:

```bash
cd /home/ankit/Desktop/ci-lab/ansible-vm-configs
virsh -c qemu:///system list --all
ansible -i inventory/lab2_inventory.py lab_vms \
  -m ansible.builtin.ping
```

The DNS and CA roles need `group_vars/all/vault.yml`. Generate three
different values and keep the Smallstep passwords stable after CA creation:

```bash
cd /home/ankit/Desktop/ci-lab/ansible-vm-configs
cp group_vars/all/vault.yml.example group_vars/all/vault.yml
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 32
# Fill technitium_admin_password, step_ca_key_password,
# and step_ca_provisioner_password with the three different values.
ansible-vault encrypt group_vars/all/vault.yml
```

The site playbook loads all Vault files for a limited host before running
tagged roles. Before the DNS/CA trust command, create and encrypt
`group_vars/ci/vault.yml` (temporary OAuth values and generated agent/gRPC
secrets), `group_vars/harbor/vault.yml`,
`group_vars/observability/vault.yml`, and `group_vars/scanner/vault.yml`,
using the service sections below for their required values. After Gitea
creates the OAuth application, replace the temporary CI OAuth values with
the real client ID and secret before deploying Woodpecker.

Create the initial CI Vault now; use temporary OAuth values until Gitea is
deployed and its OAuth application is created:

```bash
cp group_vars/ci/vault.yml.example group_vars/ci/vault.yml
openssl rand -hex 32
openssl rand -hex 32
# Fill all four values, then encrypt the file.
ansible-vault encrypt group_vars/ci/vault.yml
```

### Verify the lab2 inventory

```bash
inventory/lab2_inventory.py --host lab2-dns
inventory/lab2_inventory.py --host lab2-ci
inventory/lab2_inventory.py --host lab2-harbor
inventory/lab2_inventory.py --host lab2-observability
inventory/lab2_inventory.py --host lab2-scanner
ansible-inventory -i inventory/lab2_inventory.py --graph
ansible-playbook -i inventory/lab2_inventory.py \
  playbooks/site.yml --list-hosts --limit lab2-ci
```

Confirm:

- `lab2-dns` has IP `172.30.0.2`.
- `lab2-ci` has IP `172.30.0.10`.
- `lab2-harbor` has IP `172.30.0.20`.
- `lab2-observability` has IP `172.30.0.30`.
- `lab2-scanner` has IP `172.30.0.40`.
- `lab_vault_file` is `group_vars/all/vault.yml`.
- `lab_group_vars_files` contains `group_vars/ci.yml` for `lab2-ci`.
- `lab_services.gitea.url` is
  `https://gitea.lab2.home.arpa/`.
- `lab_services.woodpecker.url` is
  `https://woodpecker.lab2.home.arpa/`.
- `lab_services.harbor.url` is
  `https://harbor.lab2.home.arpa/`.
- `lab_services.prometheus.url` is
  `https://prometheus.lab2.home.arpa/`.
- `lab_services.grafana.url` is
  `https://grafana.lab2.home.arpa/`.
- `lab_services.elasticsearch.url` is
  `https://elasticsearch.lab2.home.arpa/`.
- `lab_services.kibana.url` is
  `https://kibana.lab2.home.arpa/`.
- `lab_services.jaeger.url` is
  `https://jaeger.lab2.home.arpa/`.
- `lab_services.jaeger_otlp.url` is
  `https://otlp-jaeger.lab2.home.arpa/`.
- `lab_services.sonarqube.url` is
  `https://sonarqube.lab2.home.arpa/`.
- `lab_services.owasp_zap.url` is
  `https://zap.lab2.home.arpa/`.
- `lab_services.trivy.url` is
  `https://trivy.lab2.home.arpa/`.

### Configure `lab2-dns` (Technitium and Smallstep CA)

The DNS and CA settings are in `inventory/lab2.yml`; the services use the
shared Vault described above. Run DNS, CA, and CA trust together so the play
can read the CA root from `lab2-dns` and distribute it to all service VMs:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags dns,ca,ca_trust \
  --limit lab2-dns,lab2-ci,lab2-harbor,lab2-observability,lab2-scanner \
  --ask-vault-pass
```

Verify DNS and CA health:

```bash
dig @172.30.0.2 harbor.lab2.home.arpa A +short
dig @172.30.0.2 jaeger.lab2.home.arpa A +short
curl --fail https://ca.lab2.home.arpa:9000/health
```

The Jaeger lookup should return `172.30.0.30`.

Configure the KVM host DNS client in a separate run. Include `lab2-dns` again
so the play can read its CA root certificate:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags ca,ca_trust,dns_client \
  --limit lab2-dns,kvm-host \
  --ask-vault-pass --ask-become-pass
```

### Configure `lab2-ci` (Gitea, then Woodpecker)

`inventory/lab2.yml` assigns Docker, Gitea, Woodpecker, K3s, Argo CD,
certificate, and Nginx roles. `group_vars/ci.yml` contains versions and service settings. Deploy
Gitea first; its initial deployment does not use the CI Vault OAuth values.
However, create and encrypt `group_vars/ci/vault.yml` before this run with
temporary OAuth client values plus distinct agent/gRPC secrets because the
playbook loads Vault files before applying tags:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags docker,gitea,certificates,nginx \
  --limit lab2-ci \
  --ask-vault-pass
```

Before the first Ansible run, create and encrypt `group_vars/ci/vault.yml`
with temporary OAuth client ID/secret values plus two distinct generated
agent/gRPC secrets. The playbook loads the Vault file even for Gitea-only
tags. Create the Woodpecker OAuth application in Gitea at
`https://gitea.lab2.home.arpa/user/settings/applications`, using
`https://woodpecker.lab2.home.arpa/authorize` as the redirect URI. Then
replace the temporary OAuth values in the existing CI Vault with the
returned client ID/secret and retain the agent/gRPC secrets:

```bash
ansible-vault edit group_vars/ci/vault.yml
```

Deploy Woodpecker after the OAuth values exist:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags docker,woodpecker,certificates,nginx \
  --limit lab2-ci \
  --ask-vault-pass
```

Verify both endpoints before continuing:

```bash
curl --fail --head https://gitea.lab2.home.arpa/
curl --fail --head https://woodpecker.lab2.home.arpa/
```

#### Deploy central Argo CD on `lab2-ci`

The `lab2-ci` host gets its own single-node K3s management cluster and Argo CD
instance. Deploy it after Gitea and Woodpecker are healthy. Use the lab2
command in Step 8 above; it selects `inventory/lab2_inventory.py` and
`--limit lab2-ci` (`172.30.0.10`).

K3s runs a single-node management cluster on the CI VM. It disables Traefik,
ServiceLB, metrics-server, and local-storage; Argo CD uses its upstream
non-HA installation. CI Nginx terminates TLS using the lab CA certificate
and proxies to Argo CD's NodePort at
`https://argocd.lab2.home.arpa/`. The app-of-apps root is optional until the
Gitea repository exists. Follow [`argocd_central/README.md`](../argocd_central/README.md)
for the three-environment repo structure, CA trust, repository credentials,
and required `dev`, `staging`, and `production` cluster names. For lab2, set
`argocd_applications_repo_url` to the `lab2` Gitea hostname and replace
`<owner>` with the repository owner before rerunning the deployment command
to create the root Application.

### Configure `lab2-harbor`

`inventory/lab2.yml` assigns Docker, Harbor, certificate, and Nginx roles to
this VM. `group_vars/harbor.yml` contains Harbor version/checksum and project
settings. Create the independent Harbor Vault from its example:

```bash
cd /home/ankit/Desktop/ci-lab/ansible-vm-configs
cp group_vars/harbor/vault.yml.example \
  group_vars/harbor/vault.yml
```

Generate three distinct values:

```bash
openssl rand -hex 32
openssl rand -hex 32
openssl rand -hex 8
```

Set the three placeholders in `group_vars/harbor/vault.yml`. The Harbor admin
and database passwords each require at least 2 characters; the generated
64-character values remain recommended. Then encrypt:

```bash
ansible-vault encrypt group_vars/harbor/vault.yml
```

The Harbor installer checksum is already configured for Harbor 2.13.0:

```text
4be66658984a97190529280f462d5acbdc967583e358af5369f619d60ac9bd76
```

Deploy Harbor and its HTTPS proxy:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags docker,harbor,certificates,nginx \
  --limit lab2-harbor \
  --ask-vault-pass
```

Verify:

```bash
dig @172.30.0.2 harbor.lab2.home.arpa A +short
curl --fail https://harbor.lab2.home.arpa/api/v2.0/health
```

### Configure `lab2-observability` (Prometheus, Grafana, ELK, Jaeger)

`inventory/lab2.yml` assigns Prometheus, Grafana, Elasticsearch, Kibana,
Jaeger, certificate, and Nginx roles to this VM. `group_vars/observability.yml`
contains versions, ports, and Jaeger storage retention. Grafana needs the
independent `grafana_admin_password` from
`group_vars/observability/vault.yml`. The Nginx role also needs Trivy's
credentials from the scanner Vault, so create that Vault before this step.

Generate and encrypt the scanner Vault before deploying this VM. It contains
the SonarQube DB password and dedicated Trivy Elasticsearch credentials:

```bash
cp group_vars/scanner/vault.yml.example group_vars/scanner/vault.yml
openssl rand -hex 32
openssl rand -hex 32
# Set sonarqube_db_password and trivy_elasticsearch_password.
ansible-vault encrypt group_vars/scanner/vault.yml
```

Create the independent Grafana admin secret and encrypt it:

```bash
cp group_vars/observability/vault.yml.example \
  group_vars/observability/vault.yml
openssl rand -hex 32
# Put the value in grafana_admin_password.
ansible-vault encrypt group_vars/observability/vault.yml
```

To add only Jaeger to an already-running observability VM, install Jaeger,
issue its certificates, and update Nginx:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags jaeger,certificates,nginx \
  --limit lab2-observability \
  --ask-vault-pass
```

For a fresh VM or a full observability refresh, deploy the collection instead:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags prometheus,grafana,elasticsearch,kibana,jaeger,certificates,nginx \
  --limit lab2-observability \
  --ask-vault-pass
```

To deploy one observability backend at a time, replace the service tag with
one of `prometheus`, `grafana`, `elasticsearch`, `kibana`, or `jaeger`. Add
`certificates,nginx` when you want its HTTPS route updated in the same run;
the Nginx role renders the full observability vhost file. For example:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags jaeger,certificates,nginx --limit lab2-observability \
  --ask-vault-pass
```

The services listen on loopback ports:

- Prometheus: `127.0.0.1:9090`
- Grafana: `127.0.0.1:3000`
- Elasticsearch: `127.0.0.1:9200`
- Kibana: `127.0.0.1:5601`
- Jaeger UI: `127.0.0.1:16686`
- Jaeger OTLP gRPC receiver: `127.0.0.1:4317`
- Jaeger OTLP HTTP receiver: `127.0.0.1:4318`

The host Nginx reverse proxy exposes:

- `https://prometheus.lab2.home.arpa/`
- `https://grafana.lab2.home.arpa/`
- `https://elasticsearch.lab2.home.arpa/`
- `https://kibana.lab2.home.arpa/`
- `https://jaeger.lab2.home.arpa/`
- `https://otlp-jaeger.lab2.home.arpa/` (OTLP over gRPC or HTTP)

Jaeger runs as a native systemd service in all-in-one mode with Badger storage
under `/var/lib/jaeger` on the observability VM. Its trace retention is 720
hours (30 days); data remains across Jaeger service and VM restarts. The UI
hostname is intended for browsers and Grafana; the OTLP hostname is the
application/collector export endpoint. Both HTTPS endpoints use certificates
issued by the lab CA. Badger is a single-node backend and does not support
horizontal scaling.

Verify the service, DNS, and HTTPS UI:

```bash
ssh -i ~/.ssh/id_ed25519 lab@172.30.0.30 \
  'sudo systemctl is-active jaeger && sudo systemctl status jaeger --no-pager'
dig @172.30.0.2 jaeger.lab2.home.arpa A +short
dig @172.30.0.2 otlp-jaeger.lab2.home.arpa A +short
curl --fail --silent --show-error --output /dev/null \
  --write-out 'Jaeger UI: HTTP %{http_code}\n' \
  https://jaeger.lab2.home.arpa/
```

The OTLP HTTP exporter endpoint is
`https://otlp-jaeger.lab2.home.arpa/v1/traces`; the OTLP gRPC endpoint is
`otlp-jaeger.lab2.home.arpa:443` with TLS enabled.

If Jaeger fails to start or Nginx returns `502`, inspect the native service
and proxy logs on `lab2-observability`:

```bash
sudo systemctl status jaeger --no-pager
sudo journalctl -u jaeger --no-pager -n 100
sudo nginx -t
sudo tail -n 100 /var/log/nginx/error.log
```

If the Jaeger journal reports `healthcheckv2: must specify at least one
protocol`, update the Jaeger role configuration from the repository. A Jaeger
role failure also prevents the later certificate and Nginx roles from running
on that host, even when their tags were selected. After Jaeger is healthy,
rerun the combined Jaeger, certificate, and Nginx command below. This lab
does not enable the optional `healthcheckv2` extension; the role waits for the
query UI directly.

The Jaeger release manifest lists the checksum for the executable inside the
archive, not for the `.tar.gz` file. The role checks the extracted executable
against that manifest automatically. After updating the role, rerun Jaeger:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags jaeger,certificates,nginx \
  --limit lab2-observability \
  --ask-vault-pass
```

Verify Elasticsearch before configuring the scanner:

```bash
curl --fail \
  --user 'trivy:<trivy-elasticsearch-password>' \
  https://elasticsearch.lab2.home.arpa/
```

The external Elasticsearch endpoint requires basic authentication. The
credentials come from `group_vars/scanner/vault.yml`; the internal
Kibana-to-Elasticsearch connection remains on loopback and does not use the
external basic-auth file.

### Configure `lab2-scanner` (SonarQube, ZAP, Trivy)

`inventory/lab2.yml` assigns SonarQube, OWASP ZAP, Trivy, certificate, and
Nginx roles. `group_vars/scanner.yml` contains native deployment modes,
versions, and the Elasticsearch URL. The scanner Vault is created before
observability because its Trivy credentials are also used by observability
Nginx. Confirm Elasticsearch is healthy, then deploy scanner services:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab2-scanner \
  --ask-vault-pass
```

The scanner VM is configured for native SonarQube, OWASP ZAP, and Trivy
deployments.
The Docker role is enabled only if `sonarqube_deployment_mode`,
`owasp_zap_deployment_mode`, or `trivy_deployment_mode` is changed to
`docker`.

Trivy's `trivy_elasticsearch_url` derives from the central
`lab_services.elasticsearch.url`, so it uses
`https://elasticsearch.lab2.home.arpa/`.

To deploy scanner services separately, use `--tags sonarqube,certificates,nginx`,
`--tags owasp_zap,certificates,nginx`, or
`--tags trivy,certificates,nginx` with `--limit lab2-scanner`. Trivy must run
after Elasticsearch is healthy.

### Deploy all lab2 VMs in dependency order

The per-VM sections above are the detailed recipes. For a full lab setup,
provision the VM config once, prepare `group_vars/all/vault.yml`, Harbor,
observability, and scanner Vault files, and then run this playbook sequence.
The CI Vault must wait until Gitea's OAuth app has been created in the browser.

From `ansible-vm-configs`, bootstrap DNS/CA and trust together, then configure
the KVM host resolver. Include `lab2-dns` in both invocations because the
common CA trust role reads the CA root fact produced by the CA role during the
same playbook run:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags dns,ca,ca_trust \
  --limit lab2-dns,lab2-ci,lab2-harbor,lab2-observability,lab2-scanner \
  --ask-vault-pass

LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags ca,ca_trust,dns_client --limit lab2-dns,kvm-host \
  --ask-vault-pass --ask-become-pass
```

Deploy Gitea, complete its OAuth setup, then deploy Woodpecker:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags docker,gitea,certificates,nginx --limit lab2-ci \
  --ask-vault-pass

# Pause here: create the Woodpecker OAuth app in Gitea, set and encrypt
# group_vars/ci/vault.yml, then continue with the next command.

LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags docker,woodpecker,certificates,nginx --limit lab2-ci \
  --ask-vault-pass
```

Deploy Harbor, observability, and finally scanner. The observability Nginx
role reads the Trivy Vault, and Trivy requires the Elasticsearch service to
be healthy:

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags docker,harbor,certificates,nginx --limit lab2-harbor \
  --ask-vault-pass

LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags prometheus,grafana,elasticsearch,kibana,jaeger,certificates,nginx \
  --limit lab2-observability --ask-vault-pass

LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py playbooks/site.yml \
  --tags sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab2-scanner --ask-vault-pass
```

### Verify SonarQube

SSH to `lab2-scanner`:

```bash
ssh -i ~/.ssh/id_ed25519 lab@172.30.0.40
```

Check Java, PostgreSQL, and SonarQube:

```bash
java -version
systemctl is-active postgresql
systemctl is-active sonarqube
/opt/sonarqube/bin/linux-x86-64/sonar.sh status
```

Expected:

- Java reports a 21.x version.
- PostgreSQL and SonarQube report `active`.
- `sonar.sh status` reports `SonarQube is running`.

Check the SonarQube API:

```bash
curl --fail http://127.0.0.1:9000/api/system/status
```

The response should contain:

```json
{"version":"26.12.0.136340","status":"UP"}
```

SonarQube can take several minutes to become ready after the first startup.

### Troubleshoot SonarQube

#### SonarQube archive returns 403

The old `25.2.0.49880` archive returns `403 AccessDenied` from the
SonarSource S3/CloudFront endpoint. The role now uses the official current
Community Build archive:

```text
26.12.0.136340
```

Verify the archive from the scanner:

```bash
curl -I -L \
  https://binaries.sonarsource.com/Distribution/sonarqube/sonarqube-26.12.0.136340.zip
```

The response should be `HTTP/2 200`.

#### UnsupportedClassVersionError

This error means the installed Java is too old:

```text
class file version 65.0
Java 17 recognizes only class file versions up to 61.0
```

SonarQube 26.12 requires Java 21 or Java 25. The native role installs
`openjdk-21-jre-headless` and sets:

```text
JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
```

Verify:

```bash
java -version
readlink -f /usr/bin/java
grep JAVA_HOME /etc/systemd/system/sonarqube.service
```

#### SonarQube service starts and exits

The `sonar.sh start` command can return success while the Java process exits
immediately. Check the SonarQube logs:

```bash
sudo journalctl -u sonarqube.service --no-pager -n 120
sudo tail -n 120 /var/lib/sonarqube/logs/sonar.log
sudo tail -n 120 /var/lib/sonarqube/logs/web.log
```

Also verify PostgreSQL:

```bash
sudo -u postgres psql -d sonarqube \
  -c "SELECT current_database(), current_user;"
```

### Verify Harbor configuration

SSH to `lab2-harbor` and verify the systemd and Nginx services:

```bash
ssh -i ~/.ssh/id_ed25519 lab@172.30.0.20

systemctl is-active harbor
systemctl is-active nginx
sudo nginx -t
```

All service checks should report `active`, and `nginx -t` should report a
successful configuration.

Check the Harbor proxy and all component health:

```bash
curl --fail http://127.0.0.1:8080/api/v2.0/health
```

The response should have `"status":"healthy"` and all components should be
healthy:

- `core`
- `database`
- `jobservice`
- `portal`
- `redis`
- `registry`
- `registryctl`

Check the Compose stack:

```bash
sudo docker compose -f /opt/harbor/docker-compose.yml ps -a
```

The proxy container is named `nginx`, and its host port is published only on
loopback:

```text
127.0.0.1:8080 -> 8080
```

Verify admin authentication and the configured project:

```bash
curl --fail --user admin:<harbor-admin-password> \
  http://127.0.0.1:8080/api/v2.0/users/current

curl --fail --user admin:<harbor-admin-password> \
  http://127.0.0.1:8080/api/v2.0/projects
```

The projects response should contain the `library` project and its retention
policy ID.

Verify the HTTPS certificate and host Nginx endpoint:

```bash
sudo openssl x509 \
  -in /etc/ssl/certs/harbor.lab2.home.arpa.crt \
  -noout \
  -subject \
  -ext subjectAltName

curl --fail https://harbor.lab2.home.arpa/api/v2.0/health
curl --fail https://harbor.lab2.home.arpa/v2/
curl --fail https://harbor.lab2.home.arpa/ \
  -o /tmp/harbor-ui.html
grep -o '<title[^>]*>[^<]*' /tmp/harbor-ui.html
```

The certificate SAN should contain `harbor.lab2.home.arpa`, the registry
endpoint should return `{}`, and the UI page title should be `Harbor`.

### Harbor troubleshooting

#### Harbor proxy returns 401

The Harbor proxy container can retain stale Nginx configuration after
`./prepare` changes the bind-mounted configuration. The proxy can then
return `401 Unauthorized` even when the core container returns `200 OK`.

The Harbor role reloads the proxy after Compose starts:

```bash
docker compose -f /opt/harbor/docker-compose.yml \
  exec -T proxy nginx -s reload
```

If a manual reload is needed:

```bash
cd /opt/harbor
sudo docker compose -f docker-compose.yml \
  exec -T proxy nginx -s reload
```

Verify the proxy again:

```bash
curl --fail http://127.0.0.1:8080/api/v2.0/health
curl --fail --user admin:<harbor-admin-password> \
  http://127.0.0.1:8080/api/v2.0/users/current
```

Do not diagnose the proxy by using the core container IP as a replacement.
The health check and project API calls must pass through the Harbor proxy,
because that is the path used by browser login and registry traffic.

#### Harbor prepare rejects the secret key

Harbor requires the secret key file to contain exactly 16 bytes. The role
writes the key without a trailing newline:

```text
/var/lib/harbor/secret/keys/secretkey
```

Check its byte length:

```bash
sudo python3 -c \
  'from pathlib import Path; p=Path("/var/lib/harbor/secret/keys/secretkey"); print(len(p.read_bytes()), repr(p.read_bytes()))'
```

The output should contain `16` and no newline.

#### Harbor prepare reports missing job logger fields

Harbor 2.13.0's `prepare` container expects `job_loggers` and
`webhook_job_http_client_timeout` in the rendered `harbor.yml`. The role
template includes those fields. If the error returns, rerun the Harbor role
after confirming `roles/harbor/templates/harbor.yml.j2` contains:

```yaml
jobservice:
  max_job_workers: 10
  max_job_duration_hours: 24
  job_loggers:
    - STD_OUTPUT
    - FILE
  logger_sweeper_duration: 1

notification:
  webhook_job_max_retry: 3
  webhook_job_http_client_timeout: 3
```

#### Harbor API returns 401

First verify the credential against the proxy:

```bash
curl --fail --user admin:<harbor-admin-password> \
  http://127.0.0.1:8080/api/v2.0/users/current
```

If that fails while core health succeeds:

1. Reload the Harbor proxy.
2. Recheck the proxy health endpoint.
3. Confirm the admin password in `group_vars/harbor/vault.yml`.
4. Check the proxy container logs:

   ```bash
   sudo docker logs nginx --tail 100
   ```

Do not use `curl -k` for normal verification. The lab2 CA root should be
trusted by the host and browser.

### Verify DNS and CA services

On `lab2-dns`:

```bash
systemctl is-active dns
systemctl is-active step-ca
dig @127.0.0.1 lab2-dns.lab2.home.arpa A +short
dig @127.0.0.1 ca.lab2.home.arpa A +short
curl --fail https://ca.lab2.home.arpa:9000/health
```

Expected:

- Both systemd services are `active`.
- Both DNS queries return `172.30.0.2`.
- The CA health command returns `{"status":"ok"}`.

Do not use `https://127.0.0.1:9000/health` for certificate verification.
The CA certificate is issued for `ca.lab2.home.arpa`, not `127.0.0.1`.

### Verify CA trust

On `lab2-dns`:

```bash
openssl verify \
  -CAfile /etc/ssl/certs/ca-certificates.crt \
  /usr/local/share/ca-certificates/lab2-root-ca.crt
```

The output should end with:

```text
/usr/local/share/ca-certificates/lab2-root-ca.crt: OK
```

The root certificate fingerprint is:

```text
66:7D:C6:ED:79:32:55:C4:7C:BF:E6:DA:8A:03:D0:F1:C3:4B:D6:FB:F3:8B:18:C3:80:37:EB:00:20:2D:4D:A9
```

### Verify Gitea and Woodpecker HTTPS

On `lab2-ci`:

```bash
systemctl is-active gitea
systemctl is-active nginx
nginx -t
curl --fail http://127.0.0.1:3000/
```

Gitea is healthy when `gitea.service` and Nginx are active, the loopback
request succeeds, and `nginx -t` passes.

The first Gitea browser request should show the Gitea installation page.
Complete the initial administrator setup before creating the Woodpecker OAuth
application.

For Woodpecker:

```bash
systemctl is-active woodpecker-server
systemctl is-active woodpecker-agent
curl --fail http://127.0.0.1:8000/
```

The Woodpecker role requires the encrypted CI Vault variables:

- `woodpecker_gitea_client_id`
- `woodpecker_gitea_client_secret`
- `woodpecker_agent_secret`
- `woodpecker_grpc_secret`

The agent and gRPC secrets must be distinct.

### Configure controller DNS

The controller's resolver must route `lab2.home.arpa` to `172.30.0.2`.
The lab2 inventory includes `kvm-host` with the `lab_dns_client` role.

```bash
LC_ALL=C.UTF-8 ansible-venv/bin/ansible-playbook \
  -i inventory/lab2_inventory.py \
  playbooks/site.yml \
  --tags ca,ca_trust,dns_client \
  --limit lab2-dns,kvm-host \
  --ask-vault-pass \
  --ask-become-pass
```

Verify:

```bash
resolvectl status
resolvectl query gitea.lab2.home.arpa
resolvectl query woodpecker.lab2.home.arpa
resolvectl query jaeger.lab2.home.arpa
```

Gitea and Woodpecker should return `172.30.0.10`; Jaeger should return
`172.30.0.30`.

The role writes a host-specific file:

```text
/etc/systemd/resolved.conf.d/10-lab2-dns.conf
```

This permits the original `lab.home.arpa` routing and lab2 routing to coexist.

### Trust the lab2 root CA in Brave

The host trust store and browser trust are separate. The browser must import
the lab2 root CA even when `curl` succeeds with system trust.

Download the root CA:

```bash
scp -i ~/.ssh/id_ed25519 \
  lab@172.30.0.2:/usr/local/share/ca-certificates/lab2-root-ca.crt \
  /tmp/lab2-root-ca.crt
```

Verify the downloaded certificate:

```bash
openssl x509 \
  -in /tmp/lab2-root-ca.crt \
  -noout \
  -subject \
  -fingerprint \
  -sha256
```

Install the NSS certificate tool and import it into Brave's shared NSS
database:

```bash
sudo apt update
sudo apt install -y libnss3-tools

certutil -d sql:$HOME/.pki/nssdb \
  -D -n "Lab2 Internal CA" 2>/dev/null || true

certutil -d sql:$HOME/.pki/nssdb \
  -A -t "C,, " \
  -n "Lab2 Internal CA" \
  -i /tmp/lab2-root-ca.crt
```

Verify:

```bash
certutil -d sql:$HOME/.pki/nssdb \
  -L -n "Lab2 Internal CA"
```

Close and reopen Brave, then load:

```text
https://gitea.lab2.home.arpa/
https://woodpecker.lab2.home.arpa/
```

The browser should show a secure connection.

### Known issues already resolved

The following failures should not recur during later VM configuration:

- `vmctl` bridge collision: `devops-lab-network` and
  `devops-lab2-network` previously generated the same `virbr-devops-l`
  bridge. `vmctl` now uses deterministic hash-based bridge names.
- Missing Vault variables: `--ask-vault-pass` decrypts a file only when
  Ansible loads it. The framework now declares `vault_file` in each topology
  and loads it through `include_vars`.
- Undefined CI variables: the generic playbook now discovers and loads
  `group_vars/<group>.yml` for each host.
- Hard-coded DNS host: `ca_trust` now uses `lab_dns_host`, so lab and lab2
  can have different DNS VM names.
- Hard-coded DNS client filename: the resolved configuration now uses
  `10-{{ lab_dns_host }}.conf`, allowing both lab DNS domains to coexist.
- Woodpecker registration closed: `WOODPECKER_OPEN` is now configurable and
  `group_vars/ci.yml` enables registration.
- Browser not secure: system trust and browser trust are separate. Import
  the lab2 root CA into Brave's NSS database.
