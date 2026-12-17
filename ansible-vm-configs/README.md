# Ansible VM configuration

This repository configures guests provisioned by the separate `kvm-lab`
project. It configures Technitium DNS and Smallstep CA on `lab-dns`
(`10.10.10.2`), distributes the lab CA trust to the VMs and KVM host, and
configures Docker, native Gitea and Woodpecker services, and Nginx on the CI
VM (`lab-ci`, `10.10.10.10`). It also configures SonarQube, OWASP ZAP, Trivy,
and HTTPS reverse proxies on the scanner VM (`lab-scanner`,
`10.10.10.40`).

The roles are deliberately composable:

- `technitium_dns`: install Technitium directly on the DNS VM as a native
  `systemd` service and create the lab zone and VM/service A records.
- `step_ca_server`: run Smallstep CA on the DNS VM and issue the lab root.
- `ca_trust`: install the public lab CA root in the system trust store on all
  inventoried guests and the KVM host.
- `lab_dns_client`: configure split-DNS routing for `lab.home.arpa` on the
  KVM host. Guests continue to use libvirt's DNS proxy, which forwards that
  zone to Technitium.
- `gitea`: install Gitea as a native `systemd` service with persistent data.
- `docker`: install and enable Docker Engine on the CI and Harbor VMs and
  when a scanner component requests Docker.
- `woodpecker`: install the server and agent as native `systemd` services;
  only pipeline steps run as Docker containers. The agent's Docker-group
  membership grants it root-equivalent access to the VM.
- `step_ca_client`: issue and automatically renew TLS certificates for the
  Gitea and Woodpecker Nginx virtual hosts.
- `nginx`: terminate HTTPS using the lab CA certificates and proxy the two
  DNS names to the loopback-only application listeners.
- `sonarqube`: run SonarQube and PostgreSQL as native services by default,
  with an optional Docker deployment, and install the SonarScanner CLI.
- `owasp_zap`: run OWASP ZAP as a native systemd service by default, with an
  optional Docker deployment for interactive DAST scans.
- `trivy`: install Trivy, generate static HTML reports, and ship JSON reports
  to Elasticsearch.
- `scanner_nginx`: terminate HTTPS and expose SonarQube, ZAP, and Trivy
  reports on separate service URLs.
- `harbor`: install the official Harbor container registry and its Docker
  Compose stack.
- `harbor_nginx`: terminate HTTPS and proxy the Harbor UI and registry API.

Application containers are not installed by `kvm-lab` cloud-init. The
provisioner creates the guests and their base login/QEMU guest agent; this
repository owns in-guest services.

## Prerequisites

On the Ansible controller, create the Python environment and install the
versions pinned in `requirements.txt`:

```bash
python3 -m venv ansible-venv
ansible-venv/bin/python -m pip install -r requirements.txt
ansible-venv/bin/ansible all -m ansible.builtin.ping
```

Run Ansible from this repository's root. The project directory must not be
world-writable or Ansible ignores its `ansible.cfg`. Confirm the effective
permissions with:

```bash
stat -c '%A %a %n' . ansible.cfg inventory inventory/hosts.yml
```

If `chmod` does not change the project directory's permissions, the workspace
may be on a mount that does not preserve Unix permissions. Do not run privileged
playbooks from a world-writable project directory. Either move/copy the project
to a filesystem with normal Unix permissions, or store a private Ansible config
outside the workspace and point it at this project's inventory and roles:

```bash
mkdir -p ~/.config/ansible
cat > ~/.config/ansible/ansible-vm-configs.cfg <<'EOF'
[defaults]
inventory = /home/ankit/data/workspace/ansible-vm-configs/inventory/hosts.yml
roles_path = /home/ankit/data/workspace/ansible-vm-configs/roles
interpreter_python = auto_silent
retry_files_enabled = False

[ssh_connection]
pipelining = True
EOF
chmod 600 ~/.config/ansible/ansible-vm-configs.cfg
export ANSIBLE_CONFIG="$HOME/.config/ansible/ansible-vm-configs.cfg"
ansible all --list-hosts
```

Also check the filesystem and parent directory permissions if the project
directory remains world-writable:

```bash
stat -c '%A %a %n' . ..
findmnt -T . -o TARGET,FSTYPE,OPTIONS
```

The current inventory uses the `lab` account and `~/.ssh/id_ed25519` to reach
`lab-ci`. Adjust `inventory/hosts.yml` if your SSH configuration differs.
The playbook uses `become: true`; the SSH account must have sudo access.

## Sequence that worked
Bootstrap DNS and the CA on the VMs first, with CA trust on those VMs:
```bash
ansible-playbook playbooks/site.yml \
  --tags dns,ca,ca_trust \
  --limit lab-dns,lab-ci,lab-harbor,lab-observability,lab-scanner \
  --ask-vault-pass
  ```

Then configure the KVM host. Include lab-dns so this run can retrieve the CA root certificate; --ask-become-pass supplies the KVM host’s sudo password:

```bash
ansible-playbook playbooks/site.yml \
  --tags ca,ca_trust,dns_client \
  --limit lab-dns,kvm-host \
  --ask-vault-pass \
  --ask-become-pass
  ```

Then try CI deployment:
``` bash
ansible-playbook playbooks/site.yml \
  --tags docker,gitea,nginx \
  --limit lab-ci \
  --ask-vault-pass
```

Then configure the scanner VM:

```bash
cp group_vars/scanner/vault.yml.example group_vars/scanner/vault.yml
# Generate a new value, then replace the sonarqube_db_password placeholder.
openssl rand -hex 32
nano group_vars/scanner/vault.yml
ansible-vault encrypt group_vars/scanner/vault.yml
ansible-playbook playbooks/site.yml \
  --tags sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab-scanner \
  --ask-vault-pass
```

The scanner vault file is [group_vars/scanner/vault.yml.example](group_vars/scanner/vault.yml.example). Copy it to
`group_vars/scanner/vault.yml`, replace every placeholder, and encrypt the
result. The local plaintext Vault file is excluded from Git.

If the Vault file already exists and is encrypted, edit it with
`ansible-vault edit group_vars/scanner/vault.yml` rather than opening it with
an ordinary editor.

The password used to unlock the encrypted Vault file is separate from the
values inside it. Choose a Vault password when running `ansible-vault
encrypt`; Ansible prompts for that password again with `--ask-vault-pass`.
Do not put the Vault password in the Vault file.

| Vault variable | Required? | How to obtain it |
|---|---|---|
| `sonarqube_db_password` | Yes | Run `openssl rand -hex 32`; use the complete 64-character output. |
| `trivy_elasticsearch_username` | Only if Elasticsearch authentication is enabled | Use the Elasticsearch account created for Trivy. |
| `trivy_elasticsearch_password` | Only if Elasticsearch authentication is enabled | Use the password for that Elasticsearch account. Generate a new password with `openssl rand -hex 32` only when creating a dedicated account. |

Do not generate or change `sonarqube_db_password` after the database has been
initialized. The password is stored in PostgreSQL and in the SonarQube
configuration; changing only one side breaks authentication. For an existing
database, update PostgreSQL and SonarQube together.

If Elasticsearch security is enabled, create a dedicated Trivy account and
role. Replace `ELASTIC_ADMIN_PASSWORD` and `TRIVY_PASSWORD` in the commands
below; `TRIVY_PASSWORD` should be the value placed in the Vault file:

```bash
export ELASTIC_ADMIN_PASSWORD='...'
export TRIVY_PASSWORD='...'

curl --fail --user "elastic:${ELASTIC_ADMIN_PASSWORD}" \
  --header 'Content-Type: application/json' \
  --request PUT \
  "http://10.10.10.30:9200/_security/role/trivy_writer" \
  --data '{
    "indices": [{
      "names": ["trivy-reports"],
      "privileges": ["create_index", "create_doc", "write"]
    }]
  }'

curl --fail --user "elastic:${ELASTIC_ADMIN_PASSWORD}" \
  --header 'Content-Type: application/json' \
  --request PUT \
  "http://10.10.10.30:9200/_security/user/trivy" \
  --data-binary @- <<EOF
{
  "password": "${TRIVY_PASSWORD}",
  "roles": ["trivy_writer"],
  "full_name": "Trivy report writer"
}
EOF
```

If Elasticsearch security is disabled, leave both optional credential variables
unset. The role sends the JSON reports without an `Authorization` header.

SonarQube also needs a project token for scans. After the SonarQube UI has
started, create a project and generate a user token in
**My Account → Security**. Store that token in a secure secret manager or pass
it only to the scan command:

```bash
sonar-scanner \
  -Dsonar.host.url=https://sonarqube.lab.home.arpa \
  -Dsonar.projectKey=<project-key> \
  -Dsonar.token=<generated-sonarqube-token>
```

The token is not needed by the Ansible deployment role; it is needed only when
running a scan. Do not add it to `group_vars/scanner.yml`.

Scanner deployment defaults to native services. The values in
[group_vars/scanner.yml](group_vars/scanner.yml) control the deployment:

| Variable | Default | Purpose |
|---|---|---|
| `sonarqube_deployment_mode` | `native` | `native` uses PostgreSQL and SonarQube systemd services; `docker` uses containers. |
| `sonarqube_native_version` | `25.2.0.49880` | SonarQube archive version for native deployment. |
| `sonarqube_docker_version` | `lts-community` | SonarQube image tag for Docker deployment. |
| `owasp_zap_deployment_mode` | `native` | `native` uses a systemd daemon; `docker` uses the ZAP container. |
| `owasp_zap_native_version` | `2.16.1` | OWASP ZAP archive version for native deployment. |
| `owasp_zap_docker_version` | `stable` | OWASP ZAP image tag for Docker deployment. |
| `trivy_deployment_mode` | `native` | `native` installs the Trivy binary; `docker` uses the Trivy container. |
| `trivy_version` | `0.58.1` | Native Trivy binary version. |
| `trivy_docker_version` | `0.58.1` | Trivy container image tag. |
| `trivy_scan_targets` | Three container images | Container images scanned by the daily Trivy timer. |
| `trivy_elasticsearch_url` | `http://10.10.10.30:9200` | Elasticsearch endpoint receiving JSON findings. |
| `trivy_elasticsearch_index` | `trivy-reports` | Elasticsearch index receiving findings. |

Set a component to `docker` in `group_vars/scanner.yml` only when you want that
component to use containers. Docker is installed only if at least one selected
component requests it. When using Docker, include the `docker` tag:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,sonarqube,owasp_zap,trivy,certificates,nginx \
  --limit lab-scanner \
  --ask-vault-pass
```

The scanner roles require the lab CA and DNS bootstrap to have completed
before the `certificates` and `nginx` tags run. The `trivy` role also requires
the Elasticsearch endpoint at `trivy_elasticsearch_url` to be reachable.

## Configure Harbor

The Harbor VM is `lab-harbor` (`10.10.10.20`). Its UI and Docker registry
endpoint are exposed at:

```text
https://harbor.lab.home.arpa/
```

Create the Harbor Vault file:

```bash
cp group_vars/harbor/vault.yml.example group_vars/harbor/vault.yml
openssl rand -hex 32
# Run the command above again for the database password.
openssl rand -hex 8
nano group_vars/harbor/vault.yml
ansible-vault encrypt group_vars/harbor/vault.yml
```

Use separate generated values for:

| Vault variable | Required value |
|---|---|
| `harbor_admin_password` | 64 hexadecimal characters from `openssl rand -hex 32`. |
| `harbor_db_password` | A different 64-character value from `openssl rand -hex 32`. |
| `harbor_secret_key` | Exactly 16 characters from `openssl rand -hex 8`. |

The Harbor role creates projects and retention policies through the Harbor API.
The default project configuration is:

```yaml
harbor_projects:
  - name: library
    public: false
    retention:
      enabled: true
      schedule: "0 0 0 * * *"
      template: latestPushedK
      params:
        latestPushedK: 10
      tag_pattern: "**"
```

This default rule retains the 10 most recently pushed tags in every repository
of the `library` project and runs daily at midnight. It applies to tags matching
`**`. Harbor does not automatically create a retention policy for a project;
the role creates or updates one when `retention.enabled` is `true`.

To add another project or change the rule, edit `harbor_projects` in
`group_vars/harbor.yml`. For example:

```yaml
harbor_projects:
  - name: library
    public: false
    retention:
      enabled: true
      schedule: "0 0 0 * * *"
      template: latestPushedK
      params:
        latestPushedK: 20
      tag_pattern: "release-*"
  - name: platform
    public: false
    retention:
      enabled: false
```

Supported retention variables:

| Variable | Meaning |
|---|---|
| `name` | Harbor project name. |
| `public` | Whether the project is public. Default: `false`. |
| `retention.enabled` | Create/update a retention policy. Set `false` to leave the project without policy management. |
| `retention.schedule` | Cron expression used by Harbor. The default runs daily at midnight. |
| `retention.template` | Harbor rule template, such as `latestPushedK`. |
| `retention.params` | Template parameters. For `latestPushedK`, set `latestPushedK` to the number of tags retained. |
| `retention.tag_pattern` | Tag selector pattern. `**` matches all tags. |

The role is idempotent: it accepts an existing project, reads its current
retention policy ID, creates a policy only when none exists, and updates the
existing policy when variables change. Setting `retention.enabled: false`
does not delete an existing policy; delete it from the Harbor UI or API if
that is intended.

The Harbor archive checksum is not secret. Download the official installer
archive and calculate its SHA-256 checksum, then replace
`harbor_archive_sha256` in `group_vars/harbor.yml`:

```bash
curl -fsSL \
  https://github.com/goharbor/harbor/releases/download/v2.13.0/harbor-offline-installer-v2.13.0.tgz \
  -o /tmp/harbor-offline-installer-v2.13.0.tgz
sha256sum /tmp/harbor-offline-installer-v2.13.0.tgz
```

The role validates the checksum before extracting the installer. Keep the
admin and database passwords unchanged after initialization. Harbor's secret
key must remain unchanged because it protects encrypted registry data.

Deploy Harbor and issue its HTTPS certificate:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,harbor,certificates,nginx \
  --limit lab-harbor \
  --ask-vault-pass
```

The Harbor role installs Docker Compose, runs the official Harbor installer,
binds Harbor's internal HTTP listener to loopback, and uses Nginx for HTTPS.
It also creates the configured projects and applies their retention policies
through Harbor's API.
The Docker registry endpoint is:

```bash
docker login harbor.lab.home.arpa
docker push harbor.lab.home.arpa/library/<image>:<tag>
```

## Configure Gitea and Woodpecker

The configured private zone is `lab.home.arpa`, matching `dns_domain` in
`kvm-lab/examples/lab.yaml`. It is defined once in `group_vars/all.yml`; keep
the KVM network's `dns_domain` in sync if you change it. The service names,
URLs, DNS records, and CA endpoint derive from that zone:

| Service | URL |
|---|---|
| Gitea | `https://gitea.<lab_domain>/` |
| Woodpecker | `https://woodpecker.<lab_domain>/` |
| SonarQube | `https://sonarqube.<lab_domain>/` |
| OWASP ZAP | `https://zap.<lab_domain>/` |
| Trivy reports | `https://trivy.<lab_domain>/` |
| Harbor | `https://harbor.<lab_domain>/` |

The playbook creates records for the lab VMs, Gitea, Woodpecker, Harbor,
SonarQube, ZAP, Trivy, and CA in Technitium. The KVM host gets split DNS routing for the
lab zone; libvirt
continues forwarding guest queries for that zone to `10.10.10.2`. TLS
certificates are issued from Smallstep and renewed automatically by
systemd-managed renewal processes. Gitea and Woodpecker certificates are
issued for 90 days; the CA enforces the same maximum, and Ansible reissues
certificates with less than 30 days remaining.

Technitium and Smallstep run directly on `lab-dns`; no Docker is installed
there. DNS listens on TCP/UDP port `53`, Technitium's web console is on port
`5380`, and the CA API is on HTTPS port `9000`. Nginx handles HTTP(S) web
traffic, not DNS packets, so DNS is served directly by Technitium. Keep the
web console and CA API reachable only inside the trusted lab network.

### Secrets and first deployment

Create the shared vault file for the DNS admin and CA signing credentials.
Copy the example and generate a random value for each of its three secrets.
Run `openssl rand -hex 32` separately for each secret; it prints 32 random
bytes as 64 hexadecimal characters:

```bash
cp group_vars/all/vault.yml.example group_vars/all/vault.yml
openssl rand -hex 32
# Run the command above two more times; use a different output for each secret.
nano group_vars/all/vault.yml
ansible-vault encrypt group_vars/all/vault.yml
```

Replace each `replace-with-...` value in the file with a different generated
value before encrypting. In particular, `step_ca_provisioner_password` is
used by the CA when it is initialized and later by clients to request
certificates. Keep it unchanged after initialization; if the CA is already
initialized, use the same provisioner password it was initialized with rather
than generating a replacement. Keep `step_ca_key_password` unchanged as well,
since it protects the CA's private key. To update an already-encrypted vault
file, use `ansible-vault edit group_vars/all/vault.yml` instead of `nano`.

Deploy the DNS server and CA, distribute the root certificate to all
inventoried machines, and configure the KVM host's lab DNS routing:

```bash
ansible-playbook playbooks/site.yml \
  --tags dns,ca,ca_trust,dns_client \
  --ask-vault-pass
```

Ansible manages the KVM host locally, so run this playbook from that host.
The Technitium installer configures the dedicated DNS VM to use its local DNS
service. The CA root key is encrypted on the DNS VM with its vault-managed
password, and the online CA issues service certificates. Keep backups of the
CA state and passwords; for stronger isolation, keep a root CA offline and
use Smallstep as an intermediate CA.

Then install Gitea, issue its Nginx certificate, and configure the HTTPS
reverse proxies:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,gitea,nginx \
  --ask-vault-pass
```

Complete Gitea's initial setup in the browser. Gitea registration is disabled,
so create accounts for the intended users. Sign in to Gitea with the account
that should own Woodpecker's OAuth application, open the avatar menu in the
upper-right, and choose **Settings** → **Applications**. You can also open
`https://gitea.<lab_domain>/user/settings/applications` directly. Create an
OAuth2 application named `Woodpecker` with this redirect URI:

```text
https://woodpecker.<lab_domain>/authorize
```

Save the application and copy its client ID and client secret into
`woodpecker_gitea_client_id` and `woodpecker_gitea_client_secret`. Keep the
client secret private; Gitea may show it only once. Generate two separate
random secrets for the Woodpecker agent and gRPC connection:

```bash
openssl rand -hex 32
openssl rand -hex 32
```

Copy `group_vars/ci/vault.yml.example` to `group_vars/ci/vault.yml`, replace
the four placeholders with the OAuth values and distinct random secrets, then
encrypt it:

```bash
cp group_vars/ci/vault.yml.example group_vars/ci/vault.yml
ansible-vault encrypt group_vars/ci/vault.yml
```

Finally deploy Woodpecker and its certificate/reverse-proxy configuration to
the CI VM:

```bash
ansible-playbook playbooks/site.yml \
  --tags docker,woodpecker,certificates,nginx \
  --limit lab-ci \
  --ask-vault-pass
```

The local Vault file is excluded by `.gitignore`; never commit unencrypted
credentials. Gitea and Woodpecker listen on loopback-only HTTP ports behind
Nginx. Gitea SSH listens directly on port `2222`. Permit TCP `80`, `443`, and
`2222` as needed. Permit DNS TCP/UDP `53` and the CA's TCP `9000` only within
the lab network. Do not expose Gitea/Woodpecker application ports `3000` and
`8000` outside the VM; Woodpecker gRPC on `9000` is loopback-only on the CI
VM. Woodpecker registration remains closed (`WOODPECKER_OPEN=false`).

Set distinct random values for both the agent and gRPC secrets in the Vault
file.

The Woodpecker agent runs as a dedicated account in the `docker` group so its
pipeline steps execute in containers through Docker Engine. Access to the
Docker socket is effectively root access on `lab-ci`; only trusted
repositories should be enabled for this agent. Workflow concurrency defaults
to two to fit the VM's configured resources.

## Extend to other VMs

Add provisioned guests to groups in `inventory/hosts.yml`, define group
variables under `group_vars/`, and add service-specific roles and plays in
`playbooks/site.yml`. Keep base configuration such as Docker independent from
application roles so it can be reused. Inventory generation from the
provisioner's `examples/lab.yaml` is not implemented yet.
