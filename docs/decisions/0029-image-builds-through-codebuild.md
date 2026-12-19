# 0029: Container image builds through CodeBuild

- Status: accepted
- Date: 2026-12-18
- Issue: #74

## Context

Bring-your-own-container guides (SageMaker training and inference, HyperPod, and others)
have the customer run `docker login`, `docker build`, `docker tag`, and `docker push` to
Amazon ECR. The AgentCore Code Interpreter has no Docker daemon (none is documented), and
the local backend must not build images on the operator's machine. These steps could not
be tested, and the steps after them (a training job or endpoint that uses the image)
could not be tested either.

Options considered: a build tool backed by AWS CodeBuild in the test account; building on
a node of the product's cluster with `run_on_nodes` or a shell (only where the guide has
one and the node has Docker); a daemonless builder in the sandbox (unverified, and the
sandbox may not allow it).

Facts (CodeBuild API reference, checked 2026-12-18): `StartBuild` takes a project name
and per-build overrides, including `sourceTypeOverride` `S3` with
`sourceLocationOverride` `bucket/key` (a ZIP file), an inline `buildspecOverride`,
`environmentVariablesOverride`, `privilegedModeOverride` (needed for Docker),
`environmentTypeOverride`, `imageOverride`, and an `idempotencyToken`. `StartBuild` has no
tags; the project does.

## Decision

- Two tools, enabled by `target.image_builds: {project, bucket}`: `build_image(context_dir,
  image_uri, dockerfile, build_args, base_registries, platform)` and
  `get_image_build(build_id)`.
- `build_image` zips the build context from the agent's working directory (where
  `write_file` writes), uploads it to the staging bucket under `<run_id>/`, and starts the
  CodeBuild project with a fixed buildspec: log in to the image's registry and any
  `base_registries`, `docker build`, and, if that succeeded, `docker push`. The agent
  supplies only values that are checked: relative paths, an ECR image URI in the run's
  region, ECR registries, `KEY=VALUE` build arguments without shell characters, and
  `linux/amd64` or `linux/arm64`.
- Every AWS call runs through the run's command runner with the customer's credentials,
  each below the backend's read timeout (ADR 0022). The tool waits up to 25 minutes; a
  longer build is checked with `get_image_build`. The reply has the image URI, digest,
  failed phases, and the end of the build log, all masked.
- The test-account template creates the project, its role, a log group (7 days), and
  the staging bucket (objects expire after a day, public access blocked, TLS only) when
  deployed with `ImageBuilds=true`. They belong to the test account, not to a run, so
  the Janitor leaves them. The role can read the bucket, write the log group, pull from
  any ECR registry (base images such as AWS Deep Learning Containers), and push only to
  repositories in its own account and region. Its rights are below the customer role's,
  so a customer-role caller that starts the project with another buildspec gains nothing.
- The pushed image goes to a repository the customer created by following the guide; the
  Janitor attributes and removes it like other resources of the run (ADR 0027).
- Each call is recorded with `substitute: image_build`. The report's header lists these
  items as steps that did not follow the customer's exact path.

## Consequences

- Guides that build their own image can be followed past the build step.
- The push runs under the project's role, not the customer's, so the customer's own ECR
  permissions are not tested by it; the agent checks the result with the customer's
  commands (`aws ecr describe-images`).
- Builds cost CodeBuild minutes in the test account (Budget, ADR 0007).
- Building on a cluster node stays possible with a shell (ADR 0028) where a guide does
  that.
