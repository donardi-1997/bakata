# A12-4 production transition: remaining gates for the pull path

Status 2026-12-20: **planning record. Nothing here is executed and production is
untouched.** It does not restate the general production-readiness documents; it
lists only what the SSM-exit / pull path still needs to move from the sandbox
accreditation to PROD.

Sources: `docs/c8-ga11-acta.md` (candidate, sandbox evidence, preconditions),
`docs/a12-4-readiness-and-t0.md`, `docs/aws-operational-readiness.md`,
`docs/qa-production-promotion.md`, `docs/qa-production-release-runbook.md`,
`docs/host-pull-closeout-and-recovery.md`,
`docs/broker-unit-and-a12-window.md`, `docs/c8-amendment-single-owner.md`,
`docs/a12-unipersonal-deviations.md`, `docs/bba-acceptance-matrix.md:34`,
`odd/tasks/mvp-technical-blockers.md` L10, L19-L27.

Legend: **DONE** with evidence; **OWNER ACT** (the owner must act in AWS or with
custody); **SECOND SIGNER**; **LIVE TEST** pending; **UNVERIFIED** in this block.

## 1. Code and candidate

| Item | Status | Evidence |
|---|---|---|
| Consolidated candidate and Full CI | **DONE** | `48cdd6ef`, run `50666664868`, success, attempt 1 (`c8-ga11-acta.md`) |
| Branch merged to main / release created | OWNER ACT | not merged; ordinary repository policy |
| Offline suites of the pull path | **DONE** | block battery 2026-12-20: 45+6+7+15+7+7+10+30 tests OK, `bci.py fast` exit 0 |

## 2. Control side (IAM, broker, closeout)

| Item | Status | Evidence |
|---|---|---|
| Broker Lambda deployed | **DONE** | `Active`, modified 2026-12-19T18:58:43Z; handler `pull_session_broker.aws_lambda_handler`, python3.12, `CodeSha256 7hFrrM88…u/n4=`, 30 s, x86_64; deployed package byte-identical to the repo handler and to the 23 `infra/iam` proposals (verified 2026-12-20) |
| Closeout role trust and session policy | **DONE (code)**; broker handler deploy OWNER ACT | L10; `session_policy_documents["release-pull-closeout"]` |
| IAM delta for grant-reader / intent sessions | **DONE** (verified 2026-12-20) | Broker inline `PullSessionBrokerIssuance`, Closeout inline `ProductionCloseoutCustodyOnly` (12 Sids) and both trusts are identical to the proposals; no managed policies attached. The broker selects the session policy text from the packaged `release-fence` proposal, which matches the repo |
| SSM sender fence (`DenySsmSendDuringPullEpoch`) | OWNER ACT for the PROD cutover | Not attached to `BakataReleaseProductionDeploy`/`Execution` (their inline policies only Allow the fixed document and PROD node); `BakataReleaseProductionStagingObserve` does not exist under that name. Sandbox A12-4 does not use these sender identities |
| PA-7b attestor identities (verifier/observer) | OWNER ACT | acta: host side done, IAM/host pending |
| Ledger exists before the first closeout | OWNER ACT / setup | `docs/host-pull-closeout-and-recovery.md` §7.7 |

## 3. Host side (PROD)

| Item | Status | Evidence |
|---|---|---|
| boto3 supports `PutObject IfNoneMatch` | **BLOCKED in PROD** | PROD image has boto3 1.34.46 (`bba-acceptance-matrix.md:34`): any pull claim fails with `claim-not-owned` until >= 1.35 |
| Runtime package, support scripts, install/observe units | UNVERIFIED on PROD | sandbox versions exist; PROD install state not read in this block |
| Owner trust, anchor, registry, floor on PROD | UNVERIFIED; requires real custody ceremony | sandbox has them under `/etc/bakata/host-agent` and `/etc/bakata-sbx/registry` |
| Rescue channel and RTO on PROD | UNVERIFIED | GA-7/GA-8 accredited in the sandbox only |
| Credential custody (agent credentials, executor/poller files) | UNVERIFIED on PROD | sandbox layout documented in the dossier |

## 4. Signatures and people

| Item | Status |
|---|---|
| Gen16 extraordinary grant (owner + verifier purposes) | SECOND SIGNER or ratified deviation D-1 |
| Rollback release (two approvals of distinct persons) | SECOND SIGNER or ratified deviation D-2 |
| Closeout observer distinct | SECOND SIGNER or ratified deviation D-3 |
| Final A-12 acta signed by a non-implementer | SECOND SIGNER or ratified deviation D-4 |
| Two persons at window opening | SECOND SIGNER or ratified deviation D-5 |
| Owner ratification of GA-11 and of each deviation | OWNER ACT |

## 5. Live validation before PROD

| Segment | Sandbox evidence | LIVE TEST remaining |
|---|---|---|
| observe by pull | **PASS** (obs8; obs14 re-ran the flow) | no |
| stage by pull (A12-8) | offline fixture and prepare CLI **DONE**; §3.7 live gate pending | yes: two real UIDs, root cache, composite artifact |
| install by pull | code and preparer **DONE**; live blocked | yes: needs the grant |
| rollback by pull | code and plan CLI **DONE**; live blocked | yes: needs two approvals |
| closeout by pull | code **DONE**; live blocked | yes: needs the observer |
| RTO / rescue by independent channel | GA-7/GA-8 sandbox | yes on PROD |

## 6. Order of acts (proposed)

1. Ratify deviations or designate the second person (§4).
2. Apply the IAM delta and deploy the broker handler (owner).
3. Upgrade the PROD host runtime (boto3) and install the runtime package and units.
4. Run the real custody ceremony for pins/registry/anchor/trust on PROD.
5. Stage -> install -> observe -> rollback -> closeout in the sandbox with the final candidate.
6. Rehearse rescue and RTO on PROD with SSM masked (short window).
7. Cutover with the pre-agreed stop conditions.

## 7. Stop conditions

Any of: missing anchor validity, mismatch of pins or registry, a failed checksum
on restore, an SSM unit that does not return to active/enabled, a rescue channel
that cannot be proven, or a required signature produced by the same act without
ratification.

## 8. Open owner decisions

1. Ratify the unipersonal deviations (`a12-unipersonal-deviations.md`) or name a
   second person.
2. Authorize the IAM delta and the broker handler deployment.
3. Authorize the PROD runtime upgrade and the custody ceremony date.

## 9. IAM delta (prepared, not applied)

Role: `arn:aws:iam::765761474007:role/BakataControlPullSessionBroker`. The exact
inline policy is `infra/iam/bakata-control-pull-session-broker.proposed.json`
field `inline_policy`: two statements (`IssueOnlyTaggedPullDispatcherSessionsFromExactFunction`
with purposes `release-pull-slot-writer/succession/grant-reader/intent/intent-recovery`,
and `IssueOnlyTaggedCloseoutSessionsFromExactFunction` with `release-pull-closeout`),
both restricted to the exact function ARN and non-transitive tags.

Because the live inline policy name is not recorded in the repository, the
procedure starts with a read-only discovery, then applies the exact document:

```powershell
$role = 'BakataControlPullSessionBroker'
aws iam list-role-policies --role-name $role --profile bakata --output json
aws iam get-role-policy --role-name $role --policy-name <NOMBRE_LEÍDO> --profile bakata --query PolicyDocument --output json
$doc = (Get-Content 'infra\iam\bakata-control-pull-session-broker.proposed.json' -Raw | ConvertFrom-Json).inline_policy | ConvertTo-Json -Depth 12
$doc | Set-Content "$env:TEMP\broker-inline.json" -Encoding UTF8
aws iam put-role-policy --role-name $role --policy-name <NOMBRE_LEÍDO> --policy-document "file://$env:TEMP\broker-inline.json" --profile bakata
```

`<NOMBRE_LEÍDO>` is filled from the first command, never guessed. After applying,
re-read with `get-role-policy` and compare byte-for-byte with the proposed
document. This is an OWNER ACT and is not executed here.

## 10. Broker package (prepared, not built)

- Handler core: `infra/ops-control/pull_session_broker.py` (its docstring says the
  AWS Lambda wiring is not part of the unit: purpose -> exact role, tagged).
- Tests: `scripts/test_pull_session_broker.py` (offline; run with
  `python scripts/test_pull_session_broker.py`).
- Deployed function: `bakata-control-pull-session-broker`, `Active`
  (2026-12-19T18:58Z, acta).
- **Gap:** the repository does not contain the Lambda packaging or deployment
  procedure, so none is invented here. Read-only verification before any deploy:
  `aws lambda get-function-configuration --function-name bakata-control-pull-session-broker --profile bakata`
  and `aws lambda get-function --function-name bakata-control-pull-session-broker --profile bakata --query Code.Sha256`.
  The owner must confirm the handler entry and the packaging procedure.

## 11. Reproducible boto3 update (prepared, not applied)

PROD's host image has boto3 1.34.46 (`docs/bba-acceptance-matrix.md:34`), which
cannot do `PutObject IfNoneMatch`; the sandbox already used an isolated
1.43.72. The exact wheel hashes are recorded in `odd/tasks/mvp-technical-blockers.md`
T25: boto3-1.43.72 `f1bbbad5…5f00`, botocore-1.43.72 `de5a1bcf…ea47`,
s3transfer-0.19.2 `d8168ecc…8ba25`, jmespath-1.1.0 `a5663118…97c64`,
python_dateutil-2.9.0.post0 `a8b2bc7b…0427`, six-1.17.0 `4721f391…274`,
urllib3-2.7.0 `9fb4c81e…6897`.

Procedure (on the target host, as root; shown for the sandbox layout, PROD needs
its own authorization and path):

```bash
d=$(mktemp -d) && cd "$d"
python3 -m pip download --no-deps boto3==1.43.72 botocore==1.43.72 s3transfer==0.19.2 \
  jmespath==1.1.0 python-dateutil==2.9.0.post0 six==1.17.0 urllib3==2.7.0
sha256sum *.whl   # must equal every hash above; any mismatch stops
python3 -m pip install --no-index --find-links . --target \
  /opt/bakata-host-agent-deps-boto3-1.43.72 \
  boto3==1.43.72 botocore==1.43.72 s3transfer==0.19.2 jmespath==1.1.0 \
  python-dateutil==2.9.0.post0 six==1.17.0 urllib3==2.7.0
PYTHONPATH=/opt/bakata-host-agent-deps-boto3-1.43.72 python3 -c 'import boto3; print(boto3.__version__)'
```

Then prepend that path to `PYTHONPATH` in the host environment file and re-run
the read-only claim probe. The full hashes are copied from T25, never retyped
from memory; a hash mismatch is a STOP. This is an OWNER ACT on PROD.

## 12. SSM sender fence (prepared, not applied)

Source: `infra/iam/bakata-prod-release-fence.proposed.json#pull_effect_epoch.ssm_sender_deny_policy`.
An identity policy only denies the roles it is attached to, so it must be attached to
every SSM sender identity that can reach the PROD node. The proposal names
`BakataReleaseProductionDeploy`, `BakataReleaseProductionExecution` and
`BakataReleaseProductionStagingObserve`.

```json
{"Version": "2012-10-17", "Statement": [
 {"Sid": "DenySsmSendDuringPullEpoch", "Effect": "Deny",
  "Action": "ssm:SendCommand", "Resource": "*"},
 {"Sid": "DenyDirectDispatcherAssumptionDuringPullEpoch", "Effect": "Deny",
  "Action": ["sts:AssumeRole", "sts:TagSession"],
  "Resource": "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher"}]}
```

Read-only state (2026-12-20): **not attached** to Deploy or Execution (their only inline
policies are `FixedProductionDeployDocumentOnly` and `SendOnlyReviewedProductionDocument`,
both Allow statements for the fixed document and the PROD node);
`BakataReleaseProductionStagingObserve` does not exist under that name; the Dispatcher has no
permissions boundary and its trust already limits the broker (exact purposes) and the Deploy role.

To apply (OWNER ACT, not executed): create one customer-managed policy from the JSON above,
attach it to each existing sender identity, and verify with
`aws iam list-attached-role-policies --role-name <role>` plus a `simulate-principal-policy`
deny check. Per the fence notes, first prove there is no other effective `SendCommand` path
to the node (Session Manager, State Manager, Automation, break-glass, root, service-linked
roles), or fence each one independently; keep it attached only during the pull epoch.

