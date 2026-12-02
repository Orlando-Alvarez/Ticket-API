# Jenkins Operations

[Back to the main README](../README.md) · [CI and Delivery](ci-cd.md)

## Controller and Agent Architecture

The operator runs the `ticket-api-jenkins` controller locally with
`jenkins/jenkins:lts-jdk21` at <http://localhost:18081>. Its inbound Docker
agent, `ticket-api-cd-agent`, connects over WebSocket on
`ticket-api-jenkins-net`. The reported setup uses Docker Desktop with WSL 2,
`unless-stopped` for the agent, and the persistent
`ticket-api-cd-agent-workspace` volume. The controller home is also persisted.
Controller startup, plugin installation, node registration, and the agent
launch remain operator-managed.

## Agent Tooling and Docker Image

Build the agent for Linux x86-64 from the repository root.

```bash
docker build --platform linux/amd64 -t ticket-api-cd-agent:roles-anywhere -f jenkins/agent/Dockerfile .
```

The [agent Dockerfile](../jenkins/agent/Dockerfile) extends
`jenkins/inbound-agent:jdk21`, installs Git, AWS CLI v2 and the Session
Manager Plugin, and runs as the `jenkins` user. It installs Ansible Core,
Boto3, and Botocore with CRT support in `/opt/ansible` and installs the
`amazon.aws` and `community.docker` collections. It pins IAM Roles Anywhere
Credential Helper `1.8.6` for Linux x86-64 and checks the download with the
`AWS_SIGNING_HELPER_SHA256` build argument. The pinned checksum is
`3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d`.
OpenSSL availability was checked in the running agent by the operator.
Register the inbound node
with label `ticket-api-cd`. The controller needs Jenkins Pipeline, Git, and
Lockable Resources support. The health pipeline also uses Timestamper.

## Workload Identity with IAM Roles Anywhere

All three jobs use `AWS_PROFILE=ticketapi-jenkins`,
`AWS_DEFAULT_REGION=us-west-2`, and `ECR_REPOSITORY=ticket-api`. The retained
profile name keeps existing pipeline and Ansible inventory references stable.
AWS CLI and Boto3 invoke the credential helper through `credential_process`.
The helper uses the client certificate and its private key to sign a
request. IAM Roles Anywhere issues temporary credentials for the bounded
Jenkins deployment role. New sessions can be obtained without an operator
sign-in while the certificate and AWS trust remain valid. Certificate
replacement has its own manual lifecycle.

```mermaid
flowchart LR
    Agent[Jenkins Docker agent] --> SDK[AWS CLI or Boto3]
    SDK --> Process[credential_process]
    Process --> Helper[aws_signing_helper]
    Key[Client certificate and private key] --> Helper
    Helper -->|"Signed request"| Trust[IAM Roles Anywhere]
    Trust -->|"Temporary role credentials"| SDK
    SDK --> Services[ECR, SSM and transfer S3]
```

See [AWS trust configuration](aws-infrastructure.md#iam-roles-anywhere-for-jenkins)
and [Security](security.md#jenkins-execution-identity).

## Certificate and Credential Configuration

In the operator-reported WSL setup, PKI material lives outside the repository
under `~/.ticket-api-pki/`. The self-signed `TicketAPI-Root-CA` uses RSA
4096, a passphrase-encrypted CA private key, and a 1,825-day validity period.
The CA signs the RSA 2048 client certificate `ticket-api-jenkins-agent`
with a 90-day validity period. The agent key has mode `0600`. Keep the CA
private key out of Jenkins and out of the agent's mounts.

| Read-only mount in the agent | Purpose |
| --- | --- |
| `/run/ticket-api/jenkins.crt` | X.509 client certificate signed by the private CA |
| `/run/ticket-api/jenkins.key` | Client private key, readable by the agent user |
| `/run/ticket-api/aws-config` | AWS profile and credential process |
| `/run/secrets/jenkins-agent-secret` | Authenticates the inbound agent to the Jenkins controller |

Set the agent environment to
`AWS_CONFIG_FILE=/run/ticket-api/aws-config`,
`AWS_SHARED_CREDENTIALS_FILE=/dev/null`,
`AWS_PROFILE=ticketapi-jenkins`, and `AWS_EC2_METADATA_DISABLED=true`.
The agent secret is for Jenkins. The certificate and private key are for AWS.
Use the Terraform output ARNs to populate the external AWS config. Keep the
`credential_process` setting on one line.

```ini
[profile ticketapi-jenkins]
region = us-west-2
credential_process = /usr/local/bin/aws_signing_helper credential-process --certificate /run/ticket-api/jenkins.crt --private-key /run/ticket-api/jenkins.key --trust-anchor-arn <TRUST_ANCHOR_ARN> --profile-arn <PROFILE_ARN> --role-arn <ROLE_ARN>
```

From Bash in WSL, check mount destinations and flags without listing source
paths or file contents.

```bash
docker inspect --format '{{range .Mounts}}{{println .Destination .RW}}{{end}}' ticket-api-cd-agent
docker exec ticket-api-cd-agent stat -c '%a %u:%g %n' /run/ticket-api/jenkins.key
```

Confirm the four authentication mounts report `false` for writable and the
agent user can read its key. These read-only diagnostics run inside the
existing agent from WSL. Keep caller identity output private.

```bash
docker exec ticket-api-cd-agent aws configure list-profiles

docker exec ticket-api-cd-agent aws_signing_helper version

docker exec ticket-api-cd-agent openssl version

docker exec ticket-api-cd-agent openssl x509 -in /run/ticket-api/jenkins.crt -noout -enddate

docker exec ticket-api-cd-agent aws sts get-caller-identity --profile ticketapi-jenkins --query Arn --output text

docker exec ticket-api-cd-agent /opt/ansible/bin/python -c 'import boto3; c = boto3.Session(profile_name="ticketapi-jenkins").get_credentials(); print(c.method if c else "unavailable")'
```

Expect `ticketapi-jenkins`, the Jenkins deployment role, and
`custom-process` for Boto3. Avoid running the credential process directly
in a console because its JSON output contains session credentials.

## Pipeline Definitions and Syntax Checks

Use **Pipeline script from SCM** with Git and a trusted branch containing the
pipeline definitions and Ansible files. Ensure the checkout can fetch
`origin/main` and contains the history needed for ancestry checks.

| Operator job | Case-sensitive Script Path | Parameters |
| --- | --- | --- |
| `ticket-api-cd-deployment` | [Jenkinsfile](../Jenkinsfile) | `RELEASE_SHA` |
| `ticket-api-rollback` | [Jenkinsfile.rollback](../Jenkinsfile.rollback) | `CURRENT_SHA` and `ROLLBACK_SHA` |
| `ticket-api-credentials-health` | [Jenkinsfile.credentials-health](../Jenkinsfile.credentials-health) | None |

For Credentials Health validation, select `feat/jenkins-roles-anywhere` in
SCM. After merge, the operator must switch the job to `main` and confirm
that the schedule uses the merged definition.

`ticket-api-cd-scm-test` was an earlier operator job. Job names live in Jenkins.
The filenames above live in Git. For edits before commit, use the Declarative
Pipeline linter in [Testing](testing.md#jenkins-pipeline-validation).
Pasting a release pipeline into **Pipeline script** and running it can
reach production operations after approval and also requires a suitable
workspace. Use the linter for syntax-only checks.

## Deployment Pipeline

| Stage | Gate or action |
| --- | --- |
| Verify AWS Identity | Calls STS with the case-sensitive `Arn` field and checks the expected assumed-role ARN. |
| Resolve Release Image | Trims and validates `RELEASE_SHA` as 40 lowercase hexadecimal characters, queries the exact `sha-<commit>` tag, and validates the `sha256:<64 lowercase hex>` digest. |
| Verify Release Commit | Fetches the remote `main` ref, verifies the object is a commit, and checks that it is reachable from `origin/main`. |
| Verify Deployment Tooling | Checks AWS CLI, Ansible, Session Manager Plugin, and STS identity. |
| Verify Ansible Inventory | Displays the host entry and resolved SSM profile for `ticket-api-ec2`. |
| Validate Deployment Playbook | Runs an Ansible syntax check for `deploy_app.yml` with the release digest. |
| Approve Deployment | Shows the commit, digest, backup, and migration implications. Restricts approval to `Admin` and records the approver. |
| Verify SSM Connectivity | Runs a hostname check on EC2 through Ansible. |
| Verify EC2 Deployment Prerequisites | Checks privileges, Docker and Compose, current API readiness, and the current digest-pinned image. Archives `previous-image.txt` with fingerprinting. |
| Verify Rollback Image | Checks the previous digest format and expected repository, then queries ECR by digest. |
| Backup PostgreSQL | Runs `backup_postgres.yml` and requires upload verification to succeed. |
| Deploy Ticket-API | Sets `DEPLOYMENT_STARTED=true` before invoking `deploy_app.yml` with the release digest. |
| Verify Deployment | Runs `verify_deployment.yml` to check the image reference, running and healthy state, and database-backed HTTP readiness. |

```mermaid
flowchart LR
    Resolve[Verify identity, commit and image] --> Validate[Check tooling and deployment configuration]
    Validate --> Approve[Manual deployment approval]
    Approve --> Preflight[SSM, EC2 preflight and previous image]
    Preflight --> Backup[PostgreSQL backup to S3]
    Backup --> Deploy[Deploy by digest]
    Deploy --> Verify[Confirm image, health and readiness]
```

The deployment preflight assumes a working installation with a healthy API
readiness endpoint and a current pinned image. Use the
[deployment runbook](deployment.md) for initial host setup. The `post failure`
hook handles diagnostic evidence as described in
[Disaster Recovery](disaster-recovery.md#deployment-failure-diagnostics).

## Controlled Rollback

Use `CURRENT_SHA` for the version you expect to be on EC2 now. Use
`ROLLBACK_SHA` for the previously published target. Both must be different
full 40-character lowercase hexadecimal commit SHAs.

| Stage | Gate or action |
| --- | --- |
| Validate Parameters | Validates both SHAs and rejects identical input. |
| Verify AWS Identity | Checks the expected STS assumed role. |
| Verify Release History | Fetches `main`, checks that both commits are in `origin/main`, and requires the target to be an ancestor of the expected current release. |
| Verify Rollback Compatibility | Requires no differences in `app/`, `alembic/`, `docker-compose.yml`, `compose.prod.yaml`, or `compose.aws.yaml`. |
| Resolve ECR Images | Resolves both exact commit tags and rejects malformed or identical digests. |
| Verify Current EC2 Release | Runs rollback preflight, compares the observed image with the expected digest, and archives `previous-image.txt`. |
| Approve Rollback | Requests operator approval with both SHAs and explains the database boundary. |
| Backup PostgreSQL | Creates and verifies a pre-change S3 backup. |
| Recheck Current Release | Repeats preflight and rechecks the current image after backup. |
| Rollback Ticket-API | Runs `deploy_app.yml` with the target digest. |
| Verify Rollback | Checks the target image, container health, and readiness using `verify_deployment.yml`. |

```mermaid
flowchart LR
    Candidate[Validate both SHAs and ancestry] --> Compare[Check selected paths and ECR digests]
    Compare --> Live[Match current EC2 digest]
    Live --> Approve[Manual rollback approval]
    Approve --> Backup[Back up PostgreSQL]
    Backup --> Recheck[Match current EC2 digest again]
    Recheck --> Restore[Deploy target image]
    Restore --> Verify[Verify digest, health and readiness]
```

The path comparison is conservative. Differences in those paths require
manual compatibility review. It omits `Dockerfile`, `pyproject.toml`,
`alembic.ini`, `nginx/`, `ansible/`, and pipeline definitions. It also does
not establish runtime database state or backward compatibility. The playbook
may run the migration service as it normally does. Recovery by image
preserves the live PostgreSQL data and does not reverse schema migrations.
The rollback preflight can inspect an unhealthy or stopped API when Docker,
the container image reference, and PostgreSQL remain available.

Both rollback preflight invocations now pass the playbook argument on a
continuous shell command. The complete rollback remains historical evidence.
With Roles Anywhere, the operator reported reaching manual approval and
intentionally aborting before a rollback was applied. A rollback failure
logs an investigation message without the deployment job's diagnostic hook.

## Credentials Health Pipeline

The health job runs independently of deployment and rollback. Jenkins
`cron('H 8 * * *')` schedules it daily at the job's hashed minute during
the 08:00 hour in the controller's time zone. The job needs the controller
and agent to be available. It timestamps logs, retains 30 builds, disables
concurrent executions of itself, and has a five-minute timeout.

| Stage | Check |
| --- | --- |
| Verify Certificate | Checks readability and uses OpenSSL to report the subject, issuer and validity dates |
| Check Certificate Expiration | Runs OpenSSL `-checkend` using the seven-day critical check first and the 30-day warning check second |
| Verify Credential Provider | Requires Boto3 to resolve `custom-process` |
| Verify AWS Identity | Confirms the expected STS assumed-role ARN |
| Verify ECR Connectivity | Queries image metadata with `--max-items 1` |

| Result | Condition |
| --- | --- |
| `SUCCESS` | More than 30 days remain and all checks pass |
| `UNSTABLE` | The 30-day check fails but the seven-day check passes and later checks succeed |
| `FAILURE` | The seven-day check fails, certificate validation fails, or another required check fails |

The health job does not take the deployment lock, change EC2 or the database,
or run a release job. It reports in Jenkins without external notifications
or an automatic deployment gate. It checks credential health. Certificate
renewal and general observability remain separate work.

## Timeouts and Locking

| Check | Deployment | Rollback |
| --- | --- | --- |
| Pipeline | 30 minutes | 30 minutes |
| Approval | 5 minutes, `Admin` restriction | Within the global timeout. Approval access depends on Jenkins policy |
| SSM connectivity and deployment prerequisites | 3 minutes each | No separate timeout for rollback preflight or recheck |
| Backup | 4 minutes | 4 minutes |
| Apply image | 10 minutes | 10 minutes |
| Final verification | 3 minutes | 3 minutes |
| Failure inspection | 2 minutes when the failure handler reaches the inspection step | No corresponding inspection hook |

`disableConcurrentBuilds()` serializes builds of each job. The Lockable
Resources plugin coordinates both jobs through `ticket-api-ec2-deployment`.
The pipeline waits while another job holds the resource. Jenkins releases it
when the lock scope ends, including after failure under normal controller
operation. The lock covers approvals and protected runtime operations. Avoid
synchronously waiting for a rollback job while holding the same resource.
The lock applies to jobs on the same controller. WSL and external automation
can still change EC2.

```mermaid
flowchart LR
    Deploy[Deployment job] --> Lock[Shared Jenkins resource]
    Rollback[Rollback job] --> Lock
    Lock -->|"One holder while the other waits"| Change[Approve, back up, apply and verify]
    Change -->|"Scope exits"| Release[Release resource]
```

## Certificate Maintenance

Certificate replacement is manual and the complete procedure is pending
validation. Coordinate it outside a release window.

1. Check the certificate expiry and verify the controller and agent are idle.
2. Generate a new agent key and issue a new certificate with the same CA.
   Preserve the required subject and issuer attributes.
3. Verify the chain with `openssl verify -CAfile "$CA_CERT" "$NEW_CERT"`.
   Compare the SHA-256 hashes of the public keys extracted with
   `openssl x509 -in "$NEW_CERT" -pubkey -noout` and
   `openssl pkey -in "$NEW_KEY" -pubout`. Set those paths locally and keep
   the private key protected with mode `0600`.
4. Test the new files in an isolated container without starting a release
   or adding the CA private key to the container.
5. Recreate the agent with the new read-only mounts and wait for it to
   reconnect.
6. Verify the STS role, ECR metadata access, and Credentials Health result
   before resuming release jobs.

Replacing a certificate does not invalidate the previous one. If a key is
exposed, authorized operators can disable the affected trust anchor or
profile to stop new sessions for identities using it. Existing sessions may
remain valid until expiry. Coordinate the impact and reconcile Terraform
afterward. This is a trust-resource response and does not revoke an individual
certificate. This deployment has no configured CRL.

## Troubleshooting and Operational Limits

| Symptom | Check |
| --- | --- |
| Job waits before stages | Check the `ticket-api-cd` label, WebSocket connection, executor, and shared lock holder. |
| Profile missing or provider differs | Check `AWS_CONFIG_FILE`, the read-only mount and the profile name. Inspect the Boto3 provider without printing credentials. |
| Certificate expired or helper fails | Check the reported end date, file readability, helper version and TLS/network connectivity. Escalate to the certificate maintenance procedure. |
| Session issuance denied | Confirm that trust anchor and profile are enabled and that the role, CA chain, subject and issuer match the configured policy. |
| STS identity mismatch or service `AccessDenied` | Check the `Arn` selector, expected deployment role, boundary and resource-specific permissions. |
| ECR lookup fails | Check the region, image tag, Git history, and ECR permissions. An unknown tag can fail before approval or backup. |
| SSM connection fails | Check the inventory profile, instance management status, Session Manager Plugin and scoped SSM and transfer-bucket permissions. |
| Backup or verification fails | Review the failed stage and AWS or Ansible error. Follow the [recovery runbook](disaster-recovery.md) before retrying. |

Keep console output and downloadable artifacts restricted. Image references,
account metadata, infrastructure locations, and error details can appear in
logs. `previous-image.txt` records a digest-pinned image reference. It contains
neither PostgreSQL data nor the prior deployment configuration. Artifacts
`recovery-report.txt` and `recovery-state.json` are discussed in the recovery
runbook. See [operator-reported evidence](testing.md#operator-verified-delivery-evidence)
for tested releases and failure scenarios, and
[workload identity validation](testing.md#jenkins-workload-identity-validation)
for certificate-based access. The active Jenkins configuration and mount
lifecycle remain managed by the operator.
