# BIF production reader identity and selective egress evidence — 2026-12-07

## Independent reader identity

CloudFormation stack `bakata-prod-dropi-reader-identity` in us-east-1 reached
CREATE_COMPLETE with termination protection enabled. Exact template from merged
#240, parameter EnableReader=false. The reader CA and leaf were generated
separately on production (SSM 94b287f3-52c2-4f8d-adff-9b64d95a3abb).
CA key and client key root-only 0400 under
/etc/bakata/research/reader-identity (0700); no keys in WordPress, Git, SSM
output or writer service. Public CA fingerprint SHA256
5A:49:86:27:A0:99:1B:99:57:5B:E5:F8:D6:7E:E2:3B:32:A2:86:69:C7:C8:A4:BB:AF:20:6E:42:B6:CD:18:A4.
Leaf subject CN=bakata-prod-dropi-catalog-reader, chain/clientAuth and key
match verified. Leaf expires 2027-03-07 16:03:48 UTC; CA expires
2027-12-07. Separate root-controlled CA retained locally for future renewal;
no automatic renewal installed for reader. Schedule and rehearse renewal
before expiry, revoke immediately if compromised, do not export CA key.

- Reader role: BakataIntelligenceDropiCatalogReader.
- Reader anchor ID: bab496f6-d084-4b2b-903a-4766c7f692f2.
- Reader profile ID: e4832a27-3259-44e5-a53d-92bd746fa470.
- Both anchor and profile verified DISABLED; duration 900 seconds.
- Role policy and profile session policy exactly match one current secret
  ARN/version/stage, GetSecretValue only; role trust exact anchor/account
  and reader subject. Writer profile remains enabled.
- No reader session, GetSecretValue, provider request or reader configuration
  installed. Effective reader authentication remains unverified. Do not enable
  until approved local runtime and independent egress/lifecycle gates pass.

## Atomic scoped firewall transitions

Pure EgressBinding contract now uses the canonical ordering returned by
iptables -S, and constructs a single two-rule IPv4 filter transaction for
iptables-restore --wait 2 --noflush. Only exact verified prior state is
accepted; duplicate scoped rules, drift and repeated transition rejected.
Deny rules remain installed in both states. No executable live allow
adapter or service is supplied by this module.

SSM eeb67b0b-e1f6-4910-808d-b5e97430ec56 proved syntax and canonical rule
ordering inside a separate network namespace. SSM
4717842f-0c85-40d1-8eac-22759d327d5d verified exact source
2f90f82ab7d48b333e2f3bc28f1ae419e4c05723: five unit tests passed and actual
TCP selectivity passed inside three isolated namespaces with veth links and
no default route to Internet. Test-only addresses (including public-looking
8.8.8.8) were assigned locally inside the isolated fixture; no real traffic
to those addresses. Port 443 carried synthetic bytes, not TLS. Prior deny,
exact approved source/destination/port pass, wrong port, wrong destination
and wrong source blocked, and atomic revoke returned to deny. WordPress/DB
container identities, start times and health unchanged. No QA changes.

Remaining gates: actual Docker NAT/DNS isolation, explicit approval of
immutable updated proxy, independently supervised live allow/revoke adapter,
durable intent and abrupt/late-create recovery, dedicated reader authentication,
full real-shaped synthetic run and explicit one-shot authorization. Keep real
capture and WordPress test button disabled until those gates pass. No provider
call or secret value was retrieved in this work.
