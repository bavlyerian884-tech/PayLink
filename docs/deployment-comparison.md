# Deployment comparison — local vs two cloud options

This is a qualitative comparison for the course project, not a live vendor quotation. Actual monthly cost depends on region, instance size, storage, outbound traffic, database tier and discounts; obtain dated quotes before making a budget claim.

| Dimension | Local Docker Compose (chosen for course) | Cloud VM + Docker Compose | Managed container platform + managed database |
|---|---|---|---|
| Cost | Lowest incremental cost when a team laptop already exists; electricity and hardware are hidden costs. | Low-to-medium baseline; pay for VM, disk, snapshots, traffic and operations. | Usually highest baseline for a small student workload; pay for container compute, load balancer, registry, managed DB and logs. |
| Scaling | Vertical only; limited by laptop resources. | Vertical scaling is simple; horizontal scaling requires load balancing and operational setup. | Best horizontal scaling and autoscaling support; requires health probes, resource limits and deployment configuration. |
| Availability | Depends on laptop power, network and availability; unsuitable for production. | Better datacenter/network reliability, but one VM is still a single point of failure unless replicated. | Highest potential availability with multi-zone managed services, subject to correct configuration and service limits. |
| Operational effort | Lowest; easiest for demonstration and debugging. | Medium; team manages OS patches, firewall, Docker, backups and monitoring. | Medium-to-high initial learning/configuration; provider manages more of the control plane. |
| Security/risk | Secrets and local network exposure must be controlled; data can be lost with device failure. | Requires hardened SSH, firewall, patching, backups and secret management. | IAM/network policies and managed secrets help, but misconfiguration and cloud cost surprises remain risks. |
| Best fit | Reproducible local grading/demo and current assignment requirement. | Small production pilot where the team wants OS/container control. | Growth, multi-replica workloads and reduced infrastructure maintenance. |

## Order-of-magnitude monthly cost (estimates, not quotations)

Assumptions: one small environment, 2 vCPU / 4 GB, 50 GB storage, light traffic, no high availability. Re-check with each provider's calculator on the day you submit.

| Option | What you pay for | Rough monthly range |
|---|---|---|
| Local Docker Compose | Nothing incremental (existing laptop); electricity and time | about 0 USD |
| Cloud VM + Compose | one VM, disk, snapshots/backups | about 15-40 USD |
| Managed containers + managed PostgreSQL | container service, managed database, load balancer, logs | about 60-200 USD (grows with replicas and a high-availability database) |

Scaling: local is limited to one machine (the API already runs 2 workers); a VM scales vertically, or horizontally with a load balancer and a shared database; managed services scale replicas automatically but the database stays the shared bottleneck, so the connection-pool and `limit-concurrency` settings in `docs/testing/load-and-resilience.md` must be sized per replica. Risk: local has a single point of failure and no off-site backup; a VM adds patching and a public attack surface; managed services add vendor lock-in and cost surprises.

## Recommendation

Use Docker Compose locally as the required baseline and for the assessed demo. For a real pilot, choose a cloud VM if budget and operational simplicity dominate; choose managed containers plus a managed relational database if availability and scaling justify the extra cost. Do not publish a numerical price without a dated region-specific calculator estimate.

## Rollback

Implemented, not just outlined: `scripts/deploy.sh` and `scripts/rollback.sh` (see [deployment.md](deployment.md)). The outline below is the policy they follow.

## Rollback outline

1. Keep the previous image tag and database backup before deployment.
2. Deploy the new image and run `/health` plus a payment/inquiry smoke test.
3. If health or smoke checks fail, restore the previous image tag and redeploy with Compose.
4. Do not automatically downgrade the database schema; use backward-compatible expand/migrate/contract migrations and restore a verified backup only under an approved recovery procedure.
