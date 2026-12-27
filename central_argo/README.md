# Central Argo CD applications

This directory is intended to be the root of a Gitea repository named
`central_argo`. The Argo CD root Application watches `apps/` recursively, so
each `Application` manifest under `apps/dev`, `apps/staging`, or
`apps/production` becomes a managed child app.

The sample layout demonstrates two source types in every environment:

- Kustomize overlays under `workloads/kustomize/overlays/<environment>`.
- A Helm chart in `workloads/helm/demo-web` with an environment-specific
  values file.

Both samples deploy an internal Nginx Service. They are examples to replace
with real applications. Pin production images by digest and set appropriate
resource, security, ingress, and persistence configuration before adapting
the examples for production workloads.

## Configure Argo CD

Create the `central_argo` repository in Gitea, push this directory's contents
to its `main` branch, and set the following in
`ansible-vm-configs/group_vars/ci.yml`:

```yaml
argocd_applications_repo_url: https://gitea.lab.home.arpa/<owner>/central_argo.git
argocd_applications_repo_revision: main
argocd_applications_repo_path: apps
```

Replace `<owner>` in the six sample manifests under `apps/` with the Gitea
owner or organization that contains the repository. If using the lab2 Gitea,
change the hostname to `gitea.lab2.home.arpa` as well.

Register the target Kubernetes clusters in Argo CD with the exact names
`dev`, `staging`, and `production`. The example child Applications use those
names as their destinations. They may point to three separate clusters or
three named targets in your setup.

Gitea is served with the lab CA. Add that CA to Argo CD's repository TLS
trust before enabling the root Application. For a private repository, also
add read-only Gitea credentials to Argo CD; keep credentials out of this
repository. Then rerun the Argo CD role to create the root Application.

## Promotion behavior

Dev and staging Applications use automated sync, pruning, and self-healing.
Production Applications are intentionally manual: review the diff and sync
them from the Argo CD UI or CLI after promotion. The root Application itself
is automated, so adding or removing a child Application manifest updates the
set of managed apps.

To add an application, create an `Application` manifest under each desired
environment directory and choose one of these source forms:

- Kustomize: set `source.path` to an overlay directory containing a
  `kustomization.yaml`.
- Helm: set `source.path` to a chart directory and set `source.helm.valueFiles`
  to environment-specific values files.

The sample manifests are deliberately small. Environment-specific values,
cluster destinations, namespaces, and sync policies are visible in each
Application manifest for easy editing.
