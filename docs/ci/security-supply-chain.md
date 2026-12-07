# Supply-chain security — initial offline / public-registry candidate

This independent PR adds a read-only security workflow. It never assumes AWS credentials, executes scanned containers or deploys. Trivy v0.77.0 Linux amd64 release is pinned to the SHA-256 reported by upstream GitHub release asset metadata: https://github.com/aquasecurity/trivy/releases/tag/v0.77.0. This is checksum verification, not a verified signature or attestation. The advisory databases remain updated at runtime.

Scope:
- Exact declared versions in the coordinator hashed lock and AgentCore pilot requirements; normalize to requirements.txt without dependency resolution or installation. SBOM coverage is checked against every declared component.
- Unique digest-pinned external images referenced by tracked Dockerfiles and Compose manifests; scan linux/amd64 remotely. Local build output tags are excluded explicitly. The inventory fails closed for an unknown mutable external reference. Inline workflow-only image references and built application images are not scanned by this workflow.
- CycloneDX SBOM and HIGH/CRITICAL vulnerability JSON, retained for seven days. A vulnerability finding or scanner/network failure fails the job; reports may be missing on scanner failure.
- Weekly schedule, manual dispatch, and relevant PR/push paths. Matrix capped at two simultaneous image jobs.

Limitations: Python transitive coverage is only as complete as the committed lists. WordPress plugins, other architectures, final built images, signing/attestation and deployment gates are follow-up work. Do not interpret this report as production certification. No required Foundation checks removed or weakened. Initial vulnerability findings may legitimately fail the candidate and must be triaged; do not bypass findings to merge.
