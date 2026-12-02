# AWS Infrastructure with Terraform

[Back to the main README](../README.md)

Terraform provisions the AWS foundation in `us-west-2`. Ansible is responsible
for operating-system configuration and application deployment after the
infrastructure exists.

## Tooling

- Terraform `>= 1.17.0, < 2.0.0`
- AWS provider constrained to `~> 6.0`
- Provider version `6.73.0` in `.terraform.lock.hcl`
- AWS CLI
- Restricted Terraform profile `ticketapi-tf`

The provider uses the standard AWS credential chain; credentials and profile
names are not embedded in Terraform.

## Terraform Resource Inventory

The table describes the resources represented by the current Terraform root
module. The baseline network, compute, runtime IAM, KMS, Parameter Store, ECR,
and S3 design has operator-reported deployment evidence. The GitHub OIDC
provider, dedicated publisher role, and inline ECR policy have also been
applied through Terraform and operator-verified. The GitHub Actions workflow
has successfully assumed the role and published an image on `main`.

| Resource | Implemented configuration |
| --- | --- |
| VPC | `10.20.0.0/16`, DNS support and hostnames enabled |
| Public subnet | `10.20.1.0/24` in `us-west-2a`, public IP assignment enabled |
| Private subnet | `10.20.2.0/24` in `us-west-2a`, no public IP assignment |
| Internet Gateway | Attached to the VPC |
| Public route table | `0.0.0.0/0` through the Internet Gateway |
| Private route table | No public default route or NAT gateway |
| Security group | Public TCP 443 ingress, no HTTP/SSH ingress, unrestricted outbound IPv4 connectivity |
| EC2 | Amazon Linux 2023, `t2.small` default, public subnet, public IP |
| Root storage | Encrypted 16 GiB gp3, deleted on instance termination |
| Instance metadata | IMDSv2 tokens required |
| EC2 IAM role/profile | Systems Manager core, pull-only ECR, scoped secret reads, and backup-prefix object permissions |
| AWS KMS | Customer-managed symmetric key, automatic key-material rotation, alias, and 30-day deletion window |
| Parameter Store | Four KMS-encrypted `SecureString` values for the application, DDNS, and Certbot |
| Amazon ECR | Private repository, immutable tags, scan on push, AES-256 encryption |
| ECR lifecycle | Expires untagged images 90 days after push. Tagged images are outside this rule |
| GitHub OIDC provider | Trusts tokens issued by GitHub Actions for the AWS STS audience |
| GitHub ECR publisher role | Trusts only this repository's `main` branch and can push only to the Ticket-API ECR repository |
| Jenkins deployment role | Trusts IAM Roles Anywhere with source and certificate restrictions, references an external permissions boundary, and has scoped ECR, SSM and transfer-bucket policies |
| Roles Anywhere trust anchor | Enabled privately managed CA certificate bundle supplied as a Terraform input |
| Roles Anywhere profile | Enabled for the Jenkins role, with a configured session duration of 3,600 seconds |
| Amazon S3 transfer bucket | Private Ansible transfers, SSE-S3 encryption, one-day object expiration |
| Amazon S3 backup bucket | Private, versioned PostgreSQL archives, SSE-S3 encryption, retention rules and Terraform destruction guard |

The private subnet currently hosts no project workload. The transfer bucket
stores temporary Ansible modules and files for SSM sessions. The separate
backup bucket stores PostgreSQL logical dumps independently of EC2.

## KMS and Parameter Store Integration

Terraform manages:

- `aws_kms_key.ticket_api_secrets`
- `aws_kms_alias.ticket_api_secrets`
- `aws_iam_role_policy.ec2_secrets_read`

With the default project and environment values, the alias is
`alias/ticket-api-dev-secrets` and the EC2 role is
`ticket-api-dev-ec2-ssm-role`. The key encrypts these Parameter Store paths:

- `/ticket-api/dev/postgres-password`
- `/ticket-api/dev/jwt-secret`
- `/ticket-api/dev/cloudflare-ddns-token`
- `/ticket-api/dev/cloudflare-certbot-token`

The first two parameters were populated with the application's existing
credentials. That migration did not rotate the database password or JWT
signing secret and did not recreate PostgreSQL. The Cloudflare parameters
provide separate credentials for A-record synchronization and Certbot DNS-01
challenges. Parameter values are not defined by
`aws_ssm_parameter` resources in this repository. This avoids placing their
plaintext values in Terraform state, but it also means parameter creation and
initial value migration are not fully reproducible from the Terraform files.

Automatic KMS rotation rotates key material, not application credentials.
PostgreSQL and JWT secret rotation remains an operational feature to design.

## Public HTTPS and Dynamic DNS

Terraform declares `aws_vpc_security_group_ingress_rule.https`, allowing
public TCP 443 to the EC2 security group. Port 22 remains closed and there is
no public port 80 rule. The AWS Compose override publishes container port 443
on the host and binds container port 80 only to `127.0.0.1:8080`.

The instance has an automatically assigned public IPv4 address rather than an
Elastic IP. Cloudflare hosts a DNS-only A record for
`api.orlandoalvarez.dev`; it is not acting as a reverse proxy, CDN, WAF, or TLS
endpoint. A host-side Python service reads the current address from IMDSv2 and
updates the existing A record through the Cloudflare API when it changes.

Nginx terminates TLS on EC2 using Let's Encrypt certificates issued through a
Certbot DNS-01 challenge. The certificate directory is mounted read-only into
the Nginx container. See [HTTPS and Dynamic DNS](https-ddns.md) for the
operational flow and recovery procedures.

## Pinned Amazon Linux AMI

The EC2 resource uses `var.ec2_ami_id` directly. Pinning the AMI prevents a
newer public Amazon Linux image from silently producing an unexpected instance
replacement plan.

An SSM public-parameter data source for the latest Amazon Linux 2023 AMI remains
declared in `compute.tf`, but it is not connected to the instance `ami`
argument.

Create a local variables file from the safe template:

```powershell
Set-Location .\terraform
Copy-Item terraform.tfvars.example terraform.tfvars
```

Replace the placeholder with a compatible `us-west-2` AMI. The populated
`terraform.tfvars` file is ignored.

Alternatively:

```powershell
$env:TF_VAR_ec2_ami_id = "ami-REPLACE_WITH_VALID_AMI"
```

## GitHub OIDC and ECR Publication

Terraform defines an IAM OpenID Connect provider for GitHub Actions and a
dedicated ECR publisher role. The role's trust policy requires both:

- Audience: `sts.amazonaws.com`
- Subject: `repo:Orlando-Alvarez/Ticket-API:ref:refs/heads/main`

This prevents pull requests, feature branches, forks, and other repositories
from satisfying the configured trust relationship. The attached inline policy
allows `ecr:GetAuthorizationToken`, which AWS requires with resource `*`, and
limits the remaining repository operations used for publication to the
Ticket-API ECR repository ARN.

The GitHub workflow requests `id-token: write` only for its publication job.
It does not store a long-lived AWS access key or secret access key in GitHub.
On a push to `main`, and only after the test, PostgreSQL integration, and Docker
build jobs succeed, it is configured to build and push an immutable
`sha-<full-commit-sha>` tag.

The [successful `main` run](https://github.com/Orlando-Alvarez/Ticket-API/actions/runs/44975797065)
shows successful OIDC authentication, ECR login, and image push. See
[CI/CD and Image Delivery](ci-cd.md) for the job dependencies and artifact
handoff.

## IAM Roles Anywhere for Jenkins

[`iam_jenkins.tf`](../terraform/iam_jenkins.tf) declares
`aws_iam_role.jenkins_deployer` (`ticket-api-dev-jenkins-deployer` with the
default variables) and `aws_iam_role_policy.jenkins_ecr_read`. The trust policy
allows `rolesanywhere.amazonaws.com` to perform `sts:AssumeRole`,
`sts:TagSession`, and `sts:SetSourceIdentity`. It requires the exact trust
anchor in `aws:SourceArn`, the owning account in `aws:SourceAccount`,
`aws:PrincipalTag/x509Subject/CN=ticket-api-jenkins-agent`, and
`aws:PrincipalTag/x509Issuer/CN=TicketAPI-Root-CA`. The earlier direct IAM
user trust has been removed. The ECR inline policy grants
`ecr:DescribeImages` and `ecr:ListImages` on the Ticket-API repository.

[`roles_anywhere.tf`](../terraform/roles_anywhere.tf) defines
`aws_rolesanywhere_trust_anchor.jenkins` and `aws_rolesanywhere_profile.jenkins`.
The private CA signs the agent certificate. The trust anchor registers the
CA's public certificate from `roles_anywhere_ca_certificate` so AWS can
validate the chain. The profile lists the deployment role and sets
`duration_seconds = 3600`. The role trust policy controls who may obtain a
session. Its identity policies and permissions boundary limit what that
session can do. See the
[IAM Roles Anywhere trust model](https://docs.aws.amazon.com/rolesanywhere/latest/userguide/trust-model.html).

Terraform attaches `TicketAPI-Jenkins-PermissionsBoundary` to the role by
referencing the ARN of a customer-managed policy created separately in AWS.
The boundary policy's document and lifecycle are outside this root module.
The `jenkins-ssm-deploy` inline policy scopes `ssm:StartSession` to the
configured EC2 instance and the Session Manager shell document. It includes
session operations subject to its session condition, transfer-bucket listing
and location, and temporary object operations under the target-instance
prefix. Image pulls, secret decryption, and backup uploads use the EC2 role.
The agent receives its external AWS profile and read-only PKI mounts through
operator-managed Docker configuration. See [Jenkins Operations](jenkins.md).

## PostgreSQL Backup Storage

[`s3_backups.tf`](../terraform/s3_backups.tf) creates a separate backup bucket
with all public access blocked, default `AES256` encryption, and versioning.
The lifecycle rule covers `postgresql/`. It expires current objects after
90 days and noncurrent versions after 30 days and aborts incomplete
multipart uploads after 7 days. The upload playbook writes under
`postgresql/automated/`. In a versioned bucket, current-object expiration can
leave older versions until their noncurrent age reaches the rule threshold.

Terraform's `prevent_destroy` protects the resource from Terraform plans
that would destroy it while the guard is present. External deletions remain
subject to AWS permissions. The bucket has no Object Lock.
[`iam_backups.tf`](../terraform/iam_backups.tf) grants the EC2 role
`s3:PutObject`, `s3:GetObject` and `s3:AbortMultipartUpload` under
`postgresql/*`. The Jenkins role uses the transfer bucket for orchestration.
See [Backup and Restore](backup-and-restore.md) for backup creation, restore
testing and disk usage limits.

## Terraform Workflow on Windows PowerShell

Run these commands from the repository root:

```powershell
$env:AWS_PROFILE = "ticketapi-tf"
# Omit the next line when terraform.tfvars contains ec2_ami_id.
$env:TF_VAR_ec2_ami_id = "ami-REPLACE_WITH_VALID_AMI"

aws sts get-caller-identity
$caPath = 'C:\secure\ticket-api-root-ca.crt'
$env:TF_VAR_roles_anywhere_ca_certificate = Get-Content -LiteralPath $caPath -Raw
Set-Location .\terraform

terraform init
terraform fmt -check
terraform validate
terraform plan '-out=ticket-api.tfplan'
terraform show ticket-api.tfplan
terraform apply ticket-api.tfplan
```

The quoted `'-out=ticket-api.tfplan'` form is intentional. It is the syntax
verified in the project's Windows PowerShell environment; the unquoted
`-out=ticket-api.tfplan` form produced an argument error there.

Review the saved plan before applying it. The workflow does not use
`-auto-approve`.

Replace `$caPath` with the location of the public CA certificate. Keep the
same approved PEM source and representation across plan and apply sessions.
If the plan shows a PEM-only difference, compare SHA-256 certificate
fingerprints locally before normalizing the text. Review any actual
certificate change explicitly. Keep private keys and saved plans outside
version control.

A recorded operator verification for the preceding security-hardening stage
reported:

```text
terraform validate: successful
terraform plan: No changes. Your infrastructure matches the configuration.
```

These are point-in-time, operator-provided results. The public HTTPS endpoint
has since been verified, but no current Terraform plan output is stored in the
repository. Repeat validation and planning against the local configuration
before any future infrastructure change.

## Outputs

Terraform currently exports:

```bash
terraform -chdir=terraform output -raw ecr_repository_url
terraform -chdir=terraform output -raw postgres_backup_bucket_name
terraform -chdir=terraform output -raw jenkins_trust_anchor_arn
terraform -chdir=terraform output -raw jenkins_roles_anywhere_profile_arn
terraform -chdir=terraform output -raw jenkins_deployer_role_arn
```

It does not export the EC2 instance ID, public IP, or Ansible transfer bucket.
The static Ansible inventory must be maintained manually when those resources
change.

## IAM Responsibilities

| Identity | Purpose |
| --- | --- |
| `ticketapi-tf` | Assumes `TicketAPI-Terraform-Deployer` to provision represented resources |
| `ticketapi-dev` | Runs Ansible through SSM and accesses the dedicated transfer bucket |
| GitHub ECR publisher role | Accepts short-lived OIDC sessions from this repository's `main` branch and pushes only to its ECR repository |
| Jenkins deployment role | Assumed through IAM Roles Anywhere with `ticketapi-jenkins` for ECR metadata, SSM sessions and scoped Ansible transfers |
| Authorized publisher profile | Supports the documented manual publication fallback |
| EC2 instance role | Registers with SSM, pulls from ECR, reads and decrypts deployment secrets, and accesses PostgreSQL backup objects |

### Terraform Controller Bootstrap

The `ticketapi-tf` profile assumes `TicketAPI-Terraform-Deployer`. That
controller role needs permission to manage the resources represented by the
Terraform configuration. During implementation, manually bootstrapped
permissions were required for:

- Creating, managing, and tagging KMS keys and aliases
- Reading the KMS key policy with `kms:GetKeyPolicy`
- Enabling and inspecting automatic KMS key rotation
- Creating the EC2 secrets inline policy with `iam:PutRolePolicy`
- Reading and listing existing inline role policies
- Managing the existing ECR resources and IAM policy attachments
- Creating and managing the GitHub OIDC provider, publisher role, and inline
  ECR policy

These are controller permissions used by Terraform. They are distinct from the
runtime permissions granted to the EC2 instance role and from the KMS key,
alias, IAM inline policy, ECR repository, and other resources that Terraform
manages.

The bootstrap permissions themselves are not fully defined by this repository.
That is a reproducibility limitation: a new controller cannot be recreated
solely from the current Terraform root module. Move this prerequisite into a
separate, controlled IAM-bootstrap process with reviewed least-privilege
policies. Do not compensate by granting broad administrator access.

The operator reported a separately configured, limited administrative IAM
policy for the Terraform role to create and manage the Jenkins role. That
administrative policy and the Jenkins boundary's rules are AWS-side bootstrap
dependencies. Provisioning authority belongs to the Terraform identity.
Jenkins uses the bounded deployment role with scoped runtime policies.

The operator reports provisioning Roles Anywhere through a separately
managed `TicketAPI-Terraform-RolesAnywhere` policy. That policy, the Jenkins
permissions boundary, and CA issuance remain bootstrap dependencies outside
the Terraform root module.

The custom EC2 inline policy allows `ssm:GetParameter` and
`ssm:GetParameters` for only the four calculated parameter ARNs. It allows
`kms:Decrypt` only against the project KMS key and constrains use to the
regional SSM service and matching `PARAMETER_ARN` encryption contexts.

These restrictions describe the custom secrets policy, not the role's entire
effective permission set. The AWS-managed `AmazonSSMManagedInstanceCore`
policy supplies additional SSM-related permissions needed for managed-instance
operation. Temporary migration permissions for `ssm:PutParameter` and
`kms:Encrypt` were removed from the custom EC2 policy after the existing
credentials were stored.

The EC2 policy does not grant Terraform provisioning authority. Conversely,
the Terraform controller's bootstrap capabilities are not application runtime
permissions and must not be transferred to EC2.

## Terraform State

No remote backend is declared. State remains local and can contain sensitive
infrastructure metadata.

`.gitignore` excludes:

- `.terraform/`
- `*.tfstate` and backups
- Real `.tfvars` files
- Saved plans
- Crash logs

Never publish local state or copy its contents into documentation, CI output,
issues, or pull requests.

## Cost Considerations

- A customer-managed KMS key has a recurring key-storage charge and KMS API
  requests can add usage charges. Automatic rotations may affect key-storage
  cost. Review the current [AWS KMS pricing](https://aws.amazon.com/kms/pricing/)
  before changing the key strategy.
- Standard Parameter Store parameters are available at no additional charge
  within their documented quotas; advanced parameters and higher-throughput
  API usage are billable. Review the current
  [AWS Systems Manager pricing](https://aws.amazon.com/systems-manager/pricing/).
- EC2, EBS, public IPv4, S3, data transfer, and related service usage remain
  billable independently of this secret-management design.
- Versioned backups, ECR tagged image storage, and requests can accrue
  charges as volume grows.
- Cloudflare plan or domain charges, if applicable, remain external to AWS.
  Let's Encrypt does not add an AWS certificate-service charge, but the host,
  public IPv4, DNS traffic, and automation still consume their respective
  services.

Pricing changes over time. The repository intentionally does not embed a
fixed monthly cost estimate.

## Current Infrastructure Limitations

- State is local and has no remote locking.
- Some IAM permissions remain manual.
- Parameter values and their initial migration are not Terraform-managed.
- Inventory and ECR registry values are environment-specific.
- The workflow currently contains an environment-specific publisher role ARN;
  the account identifier is not a credential, but portability requires making
  this value configurable.
- The Jenkins role references an account-specific boundary and trust anchor.
  A new account needs AWS-side bootstrap permissions, the approved CA
  certificate, and an issued agent certificate. Certificate replacement
  remains manual.
- The private subnet has no NAT gateway and hosts no workload.
- There is no managed database service.
- There is no load balancer, Elastic IP, managed certificate service, or
  high-availability ingress.
- Initial HTTPS certificate issuance is an operator-run step; Let's Encrypt
  renewal is automated by the repository files.
- Public reachability depends on DDNS correcting the A record after an EC2
  public-address change and on DNS cache expiration.
- Pre-change backups are implemented. Scheduled backups, recurring isolated
  restore drills, application and infrastructure monitoring, and operational
  alerting remain future work.
- Cloudflare is configured as DNS-only, so client traffic reaches the EC2
  origin directly and does not receive Cloudflare proxy protections.

