# Foundation checks: second parallel optimization

Baseline successful elapsed (2026-12-06): 258, 218, 199, 214, 222s; mean 222.2s.
Latest browser_commerce 215s, store_runtime 186s, browser_catalog 138s,
backup_restore 119s, browser_admin 96s, offline_contracts 38s, checks 7s.

Eight independent required lanes, no skipped tests. Separate intelligence
runtime (fixture unit tests, scheduler, release probe, preview) from store
runtime. Store regenerates the actual scheduler fixture with the existing
producer and validation before consuming it; no transfer of mutable state
or credentials. Split product browsing + account into their own fresh DB,
cart + checkout retain cart fixture/order; original commands unchanged.
Each browser lane bootstraps public storefront and shipping-policy fixture.
No application changes, no deploy, no QA, no AWS requests. Gate checks keeps
name, exact eight successful needs. Manual serial control mirrors the new
eight lanes, unique evidence artifact names; manifest digest recomputed
after explicit inventory review. Advisory affected-suite planner includes
both commerce lanes. Historical six-lane comparisons remain archived; new
comparison tool expects eight-lane runs.

Target roughly 2.5–3 min depending on runner queue, image caches, and
bootstrap cost; not yet measured. Extra runner/duplicated scheduler and
store bootstrap can increase aggregate Actions minutes. Independent
CI and manual serial control validation required before merge.