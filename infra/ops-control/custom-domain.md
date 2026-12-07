# Bakatá Control custom domain

The optional `CustomDomainCertificateArn` parameter enables the regional API Gateway domain `control.bakata.store` and root mapping to the existing HTTP API. Empty (default) preserves the original deployment. ACM certificate lifecycle and external Spaceship DNS remain separate from the stack; do not request another certificate during ordinary deployments.

## Production activation

1. Use the normal exact-SHA portal release validation and publication process. Deploy the template and portal ZIP from the same validated source commit; do not deploy this template with the previous single-origin Lambda package.
2. Verify AWS account 765761474007 and region us-east-1. Describe the existing ACM certificate; require ISSUED and exact domain control.bakata.store. Use that ARN as CustomDomainCertificateArn.
3. Create a CloudFormation UPDATE change set for bakata-control-portal. Preserve existing package parameters except for the newly verified release, preserve CognitoDomainPrefix, and review all changes. Reject replacement or deletion of the API, user pool, client, routes, or roles; no permissions expansion.
4. Execute the reviewed change set. After UPDATE_COMPLETE, read CustomPortalDnsTarget from stack outputs and add a Spaceship CNAME with host control and that target. Do not remove the ACM validation CNAME or alter other DNS records.
5. Verify both PortalUrl and CustomPortalUrl: HTTPS, GET /config.json returns the corresponding origin, unauthenticated GET /api/overview is denied, OAuth login with MFA, reader access and logout. Reject unknown origins; do not widen the JWT scope or IAM permissions.
6. Future stack updates must retain the configured certificate parameter (UsePreviousValue or the same ARN). An omitted/default-empty value on a fresh stack intentionally leaves the custom domain disabled.

## Release verification commands

Run from the operator's authenticated local checkout. These read-only commands verify the PR and the existing certificate without changing branch protection or infrastructure:

```powershell
gh pr checks 235 --repo donardi-1997/bakata --required
gh pr view 235 --repo donardi-1997/bakata --json headRefOid,mergeStateStatus,statusCheckRollup
aws acm describe-certificate --profile bakata --region us-east-1 --certificate-arn arn:aws:acm:us-east-1:765761474007:certificate/9ed16741-dda6-45bf-a578-934ca5f32ff3 --query "Certificate.{Domain:DomainName,Status:Status,Type:Type}"
```

For subsequent deployments, the configured certificate ARN is a stack parameter, not a secret. Read and preserve its current value; do not hardcode a replacement or silently revert to the empty default. The required Foundation checks gate must be satisfied on the current PR revision before merging.

## Rollback

Keep the original API endpoint enabled. If needed, restore the previous verified package and template or disable CustomDomainCertificateArn explicitly through a reviewed change set; remove only the control routing CNAME before disabling the mapping to avoid a dangling DNS record. Preserve the ACM validation CNAME for renewal. Do not delete or recreate Cognito users.
