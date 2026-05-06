# `lxd_container`

Generic LXD container provisioner. Applies a class profile from
`ci_runner_classes` (defined in `group_vars/ci_hosts/vars.yml`) and
attaches the container to the CI bridge.

## Variables

| Variable                | Default                                | Description                          |
|-------------------------|----------------------------------------|--------------------------------------|
| `container_name`        | `""` (required)                        | Container name (e.g., `ci-light-1`). |
| `container_class`       | `light`                                | Key of `ci_runner_classes`.          |
| `container_image`       | `ubuntu/24.04/cloud`                   | LXD image alias.                     |
| `container_image_server`| `https://images.linuxcontainers.org`   | LXD image server.                    |

## Dependencies

- `lxd_bridge`

## Status

Stub — implementation lands in Phase 3.
