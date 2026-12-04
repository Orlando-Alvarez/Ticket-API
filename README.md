# Ticket-API

A FastAPI service for managing tickets and incidents. PostgreSQL stores the
application data. GitHub Actions tests and publishes the container image, and
Jenkins deploys an approved release to Amazon EC2 through Ansible and AWS
Systems Manager.

[![CI](https://github.com/Orlando-Alvarez/Ticket-API/actions/workflows/ci.yml/badge.svg)](https://github.com/Orlando-Alvarez/Ticket-API/actions/workflows/ci.yml)
[Swagger UI](https://api.orlandoalvarez.dev/docs) · [ReDoc](https://api.orlandoalvarez.dev/redoc)

## Engineering Highlights

- The versioned REST API uses JWT authentication, Argon2 password hashing, and
  role- and resource-level authorization for users, tickets, and incidents.
- PostgreSQL constraints and Alembic migrations support audited soft deletion.
  Application tests cover authorization, resource scoping, and readiness.
- GitHub Actions gates image publication on Ruff, application tests,
  PostgreSQL integration tests, and a Docker build. It uses GitHub OIDC to
  publish immutable commit tags to private ECR.
- Jenkins resolves the requested commit to an ECR digest and requires approval
  before deploying. The deployment and rollback jobs share a lock, back up
  PostgreSQL, and verify the deployed digest, container health, and readiness.
- The local Jenkins agent uses an X.509 workload identity to obtain temporary
  AWS credentials from IAM Roles Anywhere. A daily Credentials Health job
  checks certificate expiry, the credential provider, STS, and ECR access.
- Deployment failure diagnostics capture the observed EC2 state for the
  operator. Infrastructure and deployment use Terraform and Ansible,
  respectively, with SSM in place of public SSH.
- FastAPI exposes internal Prometheus-compatible HTTP metrics, including
  request counters, latency histograms, and request and response sizes.
  Route normalization controls metric cardinality, while Nginx blocks
  external access to the metrics endpoint.
- Python dependencies are locked with uv for consistent dependency
  resolution across local development, GitHub Actions, and Docker.
- Multi-stage Docker builds separate build tooling from the non-root
  runtime image. Dependabot is configured to propose Python, Docker,
  and GitHub Actions dependency updates.

## Implementation Status

| Capability | Status |
| --- | --- |
| Backend, PostgreSQL, migrations, and Compose | Implemented and covered by application and integration tests |
| CI and main-branch ECR publication | Verified in [GitHub Actions](https://github.com/Orlando-Alvarez/Ticket-API/actions/runs/44975797065) |
| Jenkins delivery to EC2 and controlled image rollback | Implemented. Successful deployment and rollback reported by the operator |
| PostgreSQL backup and restore | Pre-change S3 backups implemented. Archive validation, upload verification, and one isolated manual restore reported by the operator |
| Recovery diagnostics and shared locking | Implemented and exercised in operator-reported failure simulations and concurrent-job tests |
| Jenkins workload identity | IAM Roles Anywhere implemented. End-to-end deployment reported by the operator |
| Scheduled credential health | Implemented. Normal and simulated threshold outcomes reported by the operator |
| Application HTTP instrumentation | Implemented and validated locally with automated tests and Docker |
| Dependency locking and multi-stage Docker builds | Implemented and validated locally |
| Automated dependency updates with Dependabot | Configured; post-merge validation pending |
| Prometheus, Grafana, infrastructure monitoring, and centralized logging | Planned |
| Scheduled database backups | Planned |

See [Testing and Validation](docs/testing.md#operator-verified-delivery-evidence)
for historical results and the scope of the Roles Anywhere tests.

## Architecture

```mermaid
flowchart LR
    CI[GitHub Actions] -->|"Publish through OIDC"| Registry[Private ECR]
    Registry -->|"Resolve commit tag to digest"| Jenkins[Jenkins Docker agent]
    Operator[Operator] -->|"Approve deployment or rollback"| Jenkins
    Jenkins -->|"X.509 signed request"| RolesAnywhere[IAM Roles Anywhere]
    RolesAnywhere -->|"Temporary deployment role credentials"| Jenkins
    Jenkins -->|"Ansible over SSM"| Host[Amazon Linux EC2]
    Host -->|"Pull selected digest"| Registry
    Host --> API[FastAPI and Alembic]
    Client[API client] -->|"HTTPS"| Proxy[Nginx on EC2]
    Proxy --> API
    API --> DB[(PostgreSQL on EC2)]
    DB -->|"Dump uploaded by EC2 instance role"| Backup[Private S3 backup bucket]
```

Terraform provisions the AWS network, EC2, IAM, ECR, S3, and KMS. The
application and migration containers use the selected image. Cloudflare
provides DNS and Nginx terminates HTTPS on the instance. The database uses a
Docker volume on the same host. See [Architecture](docs/architecture.md).

| Responsibility | Stack |
| --- | --- |
| API and access control | Python 3.12+, FastAPI, Pydantic, Uvicorn, PyJWT, Argon2 |
| Persistence | PostgreSQL 16, SQLAlchemy 2, Alembic |
| Runtime and edge | Docker, Docker Compose, Nginx, Cloudflare DNS, Certbot |
| Infrastructure and deployment | AWS, Terraform, Ansible, Systems Manager |
| AWS workload identity | GitHub OIDC, IAM Roles Anywhere, EC2 instance profile |
| CI, delivery, and testing | GitHub Actions, Jenkins, Pytest, Ruff |

## API and Local Quick Start

Routes live under `/api/v1`. Register a requester at `POST /users`, exchange
credentials at `POST /auth/token`, and send the resulting Bearer token on
protected requests. User, ticket, and incident routes enforce role and
resource ownership rules. Ticket and incident deletes are admin-only soft
deletes. Incident lists support status and severity filters and pagination.
`GET /health` reports liveness and `GET /health/ready` checks PostgreSQL.

Install Git and Docker with Compose v2.24.4 or later. Clone the repository, copy
`.env.example` to `.env`, and set local PostgreSQL values and a unique
`JWT_SECRET_KEY`. Use `cp .env.example .env` in Bash or
`Copy-Item .env.example .env` in PowerShell.

```bash
docker compose up -d --build
docker compose ps -a
```

Compose runs the one-shot Alembic migration service before the API starts.
Open [local Swagger UI](http://127.0.0.1:8080/docs) or check
[local readiness](http://127.0.0.1:8080/api/v1/health/ready). Use
`docker compose down` to stop the stack and preserve the database volume.
`docker compose down -v` deletes that volume. See
[Local Development](docs/local-development.md#authentication-example) for
authentication commands and direct Python setup.

## Continuous Integration and Delivery

GitHub Actions validates pull requests targeting `main` and pushes to `main`
and `feat/**`. Application and PostgreSQL jobs gate the Docker build.
Publication runs after the build on pushes to `main` and builds its own
image for the immutable `sha-<commit>` tag.

The deployment job takes `RELEASE_SHA`, verifies its ancestry on `main`, and
deploys the registry digest after manual approval. Jenkins uses the published
image without rebuilding it. The rollback job takes `CURRENT_SHA` and
`ROLLBACK_SHA`, checks Git history, compatibility, and the current EC2 image,
then requires approval before applying the target digest. Ubuntu WSL remains
an authorized operator alternative. See
[CI and Delivery](docs/ci-cd.md) and [Jenkins Operations](docs/jenkins.md).

The separate [Credentials Health job](docs/jenkins.md#credentials-health-pipeline)
checks the agent's certificate and AWS access on a schedule. Deployment and
rollback approvals remain independent of that job's result.

## Backup and Recovery

Both jobs create a custom-format PostgreSQL dump before changing the
application. The EC2 role uploads it to an encrypted, versioned S3 backup
bucket. The playbook checks the archive catalog, object size, and encryption
metadata. An isolated manual restore provides separate evidence that a dump
can be restored. The image rollback leaves the database and migration history
in place.

On a deployment failure after the mutation phase begins, Jenkins attempts a
read-only inspection and archives a recovery report. The operator decides
whether to retry, use the rollback job, or investigate database recovery.
See [Backup and Restore](docs/backup-and-restore.md) and
[Disaster Recovery](docs/disaster-recovery.md).

## Security and Operational Limits

GitHub, Jenkins, the operator, and EC2 use separate AWS identities. The Jenkins
agent obtains renewable AWS sessions without permanent AWS access keys. Its
X.509 private key remains sensitive, and certificate replacement is manual.
EC2 pulls images, reads scoped KMS-protected parameters, and uploads backups
with its own instance role. See [Security](docs/security.md).

The current topology has one EC2 host. Jenkins selects an image digest
but applies the deployment configuration from its SCM checkout.
Cross-job locking coordinates Jenkins jobs on the same controller. WSL
and other tools require separate operator coordination.

## Testing

Install the locked application and test dependencies using uv.

```bash
uv sync --locked --extra test
uv lock --check
uv pip check
uv run --locked --extra test ruff check app tests ansible/files/cloudflare_ddns.py
uv run --locked --extra test pytest --ignore=tests/integration -v
```

The migration integration tests require a disposable PostgreSQL database
named `ticket_api_test`. See [Testing and Validation](docs/testing.md)
for setup instructions, CI commands, and operational test evidence.

## Technical Documentation

| Area | Guide |
| --- | --- |
| System and API internals | [Architecture](docs/architecture.md), [Local Development](docs/local-development.md) |
| AWS and perimeter | [AWS Infrastructure](docs/aws-infrastructure.md), [Security](docs/security.md), [HTTPS and DDNS](docs/https-ddns.md) |
| Release and operation | [CI and Delivery](docs/ci-cd.md), [Jenkins](docs/jenkins.md), [Deployment](docs/deployment.md) |
| Data protection and recovery | [Backup and Restore](docs/backup-and-restore.md), [Disaster Recovery](docs/disaster-recovery.md) |
| Validation and rationale | [Testing](docs/testing.md), [Engineering Decisions](docs/technical-decisions.md) |

## Roadmap

1. Deploy Prometheus and Grafana locally to collect the existing FastAPI
   HTTP metrics and build reproducible application dashboards.
2. Evaluate Node Exporter, PostgreSQL metrics, Blackbox Exporter, Alertmanager
   with one notification channel, and centralized logs through Loki and
   Grafana Alloy. Size CPU, memory, and disk before extending Compose,
   Ansible, and AWS. Keep administrative surfaces private and test controlled
   failure and recovery cases.
3. Bind deployments to release-aligned configuration and promote the same
   image validated by CI.
4. Schedule backups and local cleanup, repeat isolated restore drills, and
   measure recovery objectives.
5. Rehearse certificate replacement. Improve IAM bootstrap, remote Terraform
   state and locking, and application secret rotation.

Advanced OpenTelemetry and Tempo tracing, a Kubernetes learning environment,
and further PKI automation are later options.
