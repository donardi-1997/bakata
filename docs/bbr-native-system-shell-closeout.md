# System shell preflight closeout

Operator-reported evidence, 2026-12-17. No independent execution by the author of this record.

- e8e16839: Windows 36 pass / 2 skip; WSL 36 pass / 2 skip.
- 4778a13a47301fcc63157f17d273066128e665c8: Windows 172 pass / 16 skip (15.761s); WSL 166 pass / 22 skip (5.191s). Both exit 0.
- 3ce44f720421e176ad08ccbfb3069c4c36fb86cc: native NTFS fixture, 7/7 pass, exit 0. Baseline accepted; runtime, source, manifest and ACL drift rejected; restored baseline accepted; fixture bytes unchanged.
- Fixture retained under operator home, basename bab-preflight-f7wbn3s7.

The original legitimate system PowerShell hardlink incompatibility is resolved for this fixture. General hardlink rejection remains intact. Explicit binary and signer pins are test inputs, not operational approval.

Scope: isolated synthetic runtime, checkout and bus; real system PowerShell and native catalog/ACL inspection. No system ACL modification, real BAB write, remote exchange, AWS or production operation authorized by this record.

Remaining gates: independently approved provenance, runtime-wide ACL and external dependency coverage, continuous execution custody, persistent root identity, typed native writer integration, DrvFS fail-closed mutation boundaries, migration and independent review. Full CI only at integrated block closeout before merge. No launch authority.
