# Bakatá Intelligence — Product Selection Methodology

**Stage 1 (prequalification) + Stage 2 (profitability shortlisting): methods, formulas,
data requirements, proposed architecture and roadmap.**

Status: research synthesis (2026-12-15/16). No commercial data is invented in this
document. Every numeric range attributed to a source is labelled with that source;
the only Bakatá numbers used are percentiles/counts computed from the stored catalog
snapshot (n=9,988 latest observations per identity, host read-only pack
`scripts/bk_catalog_stats.php`, run by A3). The worked example in §7.5 uses
**explicitly synthetic toy rows**, not catalog data.

Constraints honoured throughout (operator directives):

- Deterministic, explainable, reproducible methods only; no per-product AI/LLM scoring.
- Efficient on the 4 GB instance (PHP/MariaDB, ~10⁴ rows).
- No new Dropi captures, no contracted external APIs/services, no scraping.
- No arbitrary discard quotas (cutting to a target volume is forbidden, §8).
- Stage-1 persistence resolution (P0) has priority; this document does not change it.

---

## 1. Where Bakatá is today (factual baseline)

Stage 1 exists as deterministic rules over stored observations
(`CommercialPrequalification`: 21 rules, statuses
`apto | en_observacion | descartado_temporal`, failure classes
`missing_data | confirmed_restriction | unverified_risk`, freshness shield so stale
evidence can never discard, configurable versioned option
`bakata_prequal_rules_v1`, simulation without persistence). Thresholds were calibrated
from the observed snapshot percentiles and remain marked `provisional=true` pending
measurement of the joint APTO rate on the first real evaluation run.

Stored fields available per product (exhaustive): `sku`, `title`, `display_price`
(derived: Dropi `sale_price` + plan increment, rounded), `suggested_price`,
`display_stock` (`null` for VARIABLE products), `category` (combined label string),
`warehouse` (supplier display label), `store`, `external_id`, observation timestamp.
**Not stored:** acquisition cost, shipping/logistics, fees, returns, currency,
images, descriptions, product type, weights/dimensions, sales of any kind.

Observed snapshot facts used below (n=9,988 latest per identity): stock-null 2,982
(29,9%), stock-zero 1,328, category-missing 1,402, sku-missing 1,576, duplicate-SKU
suspects 504 groups/2,056 products, stale (>24 h) 5,886 (59%), digest mismatches 0.
Percentiles: positive stock p25=29, median=99; suggested p25=32,700, p75=90,000;
spread (both positive) median=23,000. (COP integers, presentation units.)

---

## 2. Methods compared

### 2.1 Assortment Optimization — reject now, defer to Stage 3+

Assortment optimization chooses subset *S* maximizing expected revenue under a choice
model `p_i(x)` (cannibalization, no-purchase option) [S1]. Under unconstrained MNL the
optimum is revenue-ordered and polynomial (Talluri & van Ryzin) [S2]; under richer
choice models or space constraints it is NP-hard and solved with MIP solvers [S1][S5][S6].
Every family needs preference/choice parameters estimated from transactions and true
per-product revenue/margin [S1][S4]. Bakatá has zero sales, no margins, no shelf space
(dropshipping), no dimensions. **Fatal data objection, not a compute objection.**
Borrow only the concept of category-coverage reporting.

### 2.2 MCDA family

| Method | Data needed | Complexity @10k | Explainability | Cold-start fit | Verdict |
|---|---|---|---|---|---|
| AHP | Pairwise judgments (alternatives: ~50M pairs/criterion at 10k — impossible) | Compute trivial; elicitation impossible | Medium at criteria level only | Mechanical yes | **Reject** for ranking; optional criteria-weight workshop only |
| TOPSIS (classic) | Matrix + weights + normalization choice | O(n·m) | Medium (ideal metaphor; score opaque) | Yes mechanically | **Reject classic** (rank reversal under catalog churn); fixed-reference variant only as Stage-3 comparator |
| VIKOR | As TOPSIS + strategy weight v; S/R/Q rankings | O(n·m) | Low (three rankings; Q formula opaque; advantage threshold 1/(J−1) ≈ 10⁻⁴ at 10k) | Yes mechanically | **Reject** for bulk ranking |
| PROMETHEE II | Pairwise + per-criterion preference function + thresholds | Naive O(m·n²) ≈ 50M pairs × m | Low–medium | Yes, thresholds unjustifiable pre-data | **Reject @10k** |
| ELECTRE | Weights + q/p/v thresholds + distillation | Naive O(m·n²) | Low (credibility machinery) | Yes | **Reject as engine**; veto idea already lives in Stage-1 rules |
| **Pareto / skyline (stratified)** | Objective directions only | O(n·log n)–O(n·(log n)^(d−2)), d≤3 | **High** (one-sentence dominance reason) | **Yes** — no sales needed | **Adopt as Stage-2 primary filter** |

Benchmark warning (Salabun et al.): MCDA rankings are jointly sensitive to method,
normalization, weighting and parameters [S10] — a reproducibility risk for an operator
tool unless scales/weights are frozen ex ante.

### 2.3 Pareto frontier (adopted primary filter)

Dominance needs only directions — no weights, normalization, thresholds or commensurable
units [S22]. Within a comparable stratum (exact normalized `category` string), with
d≤3 objectives (§6), non-dominated sorting yields layers; members are incomparable by
construction, so a declared secondary order is still required for a queue. **Nobody is
discarded by Pareto**: dominated products stay in later layers; layer sizes are
data-driven outputs to report, never targets. Missing stock is never imputed.

### 2.4 ABC / XYZ — defer until real sales exist

ABC = annual consumption value (qty × unit cost); XYZ = CV of periodic demand
(`σ/μ`, disputed cut-offs 0.5/1.0 vs 0.25/0.5 in the literature). With zero sales both
are mathematically undefined. Stock/price proxies labelled "ABC" would be score
laundering. Revisit after a full seasonal cycle (≥12 monthly buckets) of matured COD
orders with exposure/stock-out flags; compute cost is trivial — waiting for clean data
is the real cost [1][3][4].

### 2.5 Multi-Armed Bandits — defer until trigger gates hold

ε-greedy, UCB1 and Thompson Sampling all need logged propensities, matured rewards and
a feasible arm count. For COD, rewards are structurally delayed (dispatch → attempt →
refusal/return maturity); treating not-yet-matured as negative corrupts learning
[9][10][11]. ~10⁴ arms is hopelessly sparse. **Trigger conditions** (all required):
matured net-contribution reward computable after a fixed COD window; logging live with
known propensities under an operator-set exploration budget; shortlist small enough for
a prospective power calculation (Δ, α, power pre-stated); stationarity management via
snapshot versioning; seed+propensity+decision log for replayability (UCB preferred if
determinism is prioritized). Until then: deterministic rules + logged human decisions —
that log is what makes a future bandit evaluable [5][7][8].

### 2.6 Sensitivity & scenario analysis — adopt now

Deterministic first: threshold sweeps over observed-percentile grids (report pass
counts, Jaccard overlap vs base, flip lists), one-at-a-time tornado over weights/gates,
two-way tables for interacting pairs, named scenarios from observed quantiles. Seeded
Monte Carlo only over empirical distributions (bootstrap/quantile functions), with
algorithm+seed+N logged; never sample weights/pre-sales "demand" from invented priors.
Fragile thresholds (large flip lists) become human-review bands, honestly reported.

---

## 3. Unit economics for COD dropshipping (formulas + attributed ranges)

### 3.1 Notation and the display_price trap

`display_price` **already embeds** the Dropi plan increment — never count it twice.
`suggested_price − display_price` is price positioning vs the supplier's suggestion,
**not margin**. True acquisition cost `C_acq` (what Bakatá actually pays per dispatched
unit) is an **operator-declared config mapping**, not derivable from stored fields;
back-deriving `sale_price = display_price − increment` is approximate (± rounding), so
future syncs should capture raw `sale_price` provenance.

Per dispatched COD order, with `P` = amount paid at the door (normally
`display_price`), `r` = refusal/RTO rate per dispatched order, `q` = post-delivery
return rate per delivered order, `F_out/F_ret` freight out/return, `F_cod` collection
fee, `F_gw` gateway fee (prepaid share only), `CAC_d` ad cost per dispatched order,
`K_pack/K_handle` packaging/handling:

```
CM_kept        = P − C_acq − F_out − F_cod − F_gw − K_pack − CAC_d − K_handle
Loss_RTO       = F_out + F_ret + K_pack + CAC_d + K_handle   (no revenue)
Loss_postdel   = refund P − recoverable value + return freight/handling
E[CM_ship]     = (1−r)·[(1−q)·CM_kept − q·Loss_postdel] − r·Loss_RTO
E[Revenue]     = (1−r)·P                                     (COD: no gateway % if refused)
CAC_max        = E[CM_ship] solved with CAC_d = 0
r* (break-even)= CM_kept / (CM_kept + Loss_RTO)
CAC per kept   = CAC_d / [(1−r)(1−q)]
```

Estimates that drop the `r·Loss_RTO` term systematically overstate margin — the central
COD-literature warning (general framing: Rework unit economics [R1], dropshipping
pricing guides [R2][R3]).

### 3.2 Attributed cost evidence (NOT Bakatá rates)

| Cost | Structure / attributed range |
|---|---|
| Acquisition `C_acq` | No reliable public CO % exists. Dropi's own blog warns fees vary with weight/destination/declared value/agreement and against copying generic tariffs [R4]. One operator blog contradicts itself (2–5% commission in header; "no commission" in body) [R5] → **operator-declared**, per plan/provider agreement. |
| Outbound freight `F_out` | Zone × weight/volumetric bracket. Probability Nov-2026 1 kg COD samples, Medellín origin: COP 10,291–35,314 across 8 destinations × 3 carriers; Bogotá-origin all-in (incl. insurance+recaudo) COP 21,458–33,658 [R6][R7] (Tier 2, single-box samples). |
| COD fee `F_cod` | `a + b·P_declared` + insurance (flat/%/0 by carrier). Sample @COP 99,900: recaudo COP 7,494–8,799 by carrier; Interrapidísimo rises with ticket (7,854 → 18,564 across 90k→270k) [R6]. |
| Refusal `r` | Colombia literature convergence **15–30%** per dispatched COD order: Probability calculator 15–30% by category/city [R8]; Dropi channel data ~20–22% non-delivery via WhatsApp vs ~25% via landing (channel-specific, Tier 2) [R4]; operator claim 15–30% with confirmation [R5]; LatAm benchmarks <10% excellent … >30% critical [R9]. **Scenario band only.** |
| Post-delivery returns `q` | Distinct from RTO; Colombian retracto window shortened 30→15 days (2024 law) [R10]. No Tier-1 category rates found → scenario input only. |
| Prepaid gateway `F_gw` | Bold: 2,99% + COP 900 (Visa/MC), 3,29% + 900 others, PSE/wallets 2,89% + 900, +1% intl [R11]. Wompi: 2,65% + $700 + VAT (monthly) … 2,85% + $800 + VAT (daily) [R12]. Tier 1 snapshots; prepaid share only. |
| CAC | No defensible CO prior pre-sales. Global guide ranges are US-centric [R1]; one CO operator claims Facebook CPA COP 20,000–30,000 [R5]. → declared scenario grid, never a measurement. |

Market-context caution: CCCE/MinTIC put cash-on-collection at only ~2,7–4,2% of
transactions (cards/PSE dominate) [R13][R14], while a Shopify-platform survey gets
24,8% COD adoption among its stores [R15] — different denominators; neither is a
Bakatá demand estimate.

### 3.3 Sensitivity ranking (literature)

1. **Refusal rate r** — each point destroys a kept margin *and* adds double freight +
   sunk CAC; confirmation-before-dispatch is the main lever. 2. **CAC** (amplified by
   `1/[(1−r)(1−q)]`). 3. **Ticket vs fixed logistics** (low tickets carry structurally
   higher logistics %). 4. **`C_acq` mapping**. 5. **Zone/weight freight** (~3,4× route
   dispersion in samples; speed feeds back into `r`). 6. COD % + insurance. 7. Returns
   `q`. 8. Gateway % (smallest).

Stage 2 must therefore report sensitivity over `r`, CAC, shipping zone and the `C_acq`
mapping — never a single margin number.

---

## 4. External signal sources — evaluation

Reproducibility principle: no live source is re-runnable identically (sampling, rolling
windows, churn). Determinism exists only at the **snapshot artifact** level:
`{source URL, exact query/filters, timestamp+TZ, operator, raw file, SHA-256}`, scored
offline. Never query live sources at scoring time.

| Source | Access today (no contracting) | Can evidence | Cannot evidence | Reproducibility | Compliance |
|---|---|---|---|---|---|
| Google Trends web UI | Free; manual CSV per query (≤5 terms compare) | Relative interest 0–100 **per request**, geo/time-trend direction for *terms* | Absolute volume, sales, SKU demand | **Low** — stated sample + injected noise + per-request rescaling [G1] | Manual intended; automated endpoint scraping = ToS risk + 429s |
| Google Trends unofficial/pytrends | Internal endpoints; pytrends archived (2023), frequent 429 | Same data programmatically | — | Not reproducible (session-bound) | Do not build on it |
| Google Trends official API | Alpha, application-gated (Jul 2025) | Consistently scaled interest, ISO geo [G2] | Absolute volumes, sales | Would be deterministic if granted | **Defer** (requires approval) |
| Meta Ads Library web | Free by country (CO), advertiser, keyword | Competitors *actively advertising* in CO: advertiser, creative, start date, landing page | Spend/impressions/CAC for CO commercial ads | Low (churn) | Manual intended; bulk scraping risks enforcement |
| Meta Ads Library API | Free after app + identity verification | Scope = political/issue worldwide + EU-delivered aggregates | **CO commercial ads are out of scope** | Deterministic within scope — wrong scope | Defer API |
| TikTok Creative Center | Free public hub, login for depth | Ads/Top Products heat for CO by industry/period (opaque ranking) | COD conversion, margins, own-store demand | Low (rolling 7/30d, churn) | Manual snapshots only; no public rankings API |
| Mercado Libre CO web | Manual browsing | Listing counts, visible prices, seller multiplicity (qualitative) | Sold volume, conversion | Snapshot-only | Manual fine; bulk extraction = scraping |
| Mercado Libre API | Developer Program + OAuth; §7.6 prohibits scraping; §2 purpose limits; sales statistics need express authorization (§5.4) | Authorized listing search, bucketed stock | Sales/conversion statistics without authorization | Raw snapshot artifact only | **Excluded under "without contracting"; defer** |
| Stored Dropi fields | Already stored, zero marginal cost | Internal catalog structure (§5) | External demand/competition, velocity, true margin | **Perfect** — pure function of snapshot | None (internal) |

**Legitimately derivable today from stored fields alone:** category breadth/
concentration (counts, top-share, Herfindahl), warehouse concurrency per category,
price-tier crowding **within Dropi's catalog** (bands fixed in declared config),
suggested-vs-display spread (positioning only), non-null stock availability shares
(null stock = unknown/VARIABLE, never 0), exact-duplicate SKU/title counts. **Never**
demand, velocity, true cost, shipping feasibility, or external competition.

---

## 5. Stage-2 pipeline (proposed architecture)

```
stored snapshot (versioned)
  -> Stage 1 rules (existing)                      [gate G0, never overridden]
  -> stratified Pareto layers (§6)                  [weight-free reduction]
  -> Bakatá Opportunity Score triple (O, C, R)     [§7, computed on G0 survivors]
  -> deterministic queue: layer, then O desc, C desc, R asc, (store, external_id)
  -> operator review / profitability evaluation    [declared costs only, §3]
```

Determinism contract:
`score = f(snapshot_id, rules_version, config_sha256, [frozen external snapshot ids], [sales window id])`.
No live external calls at scoring time. Every output carries snapshot id/hash, spec
version, basis N per component, and raw values beside percentiles. Same inputs ⇒
byte-identical outputs. Complexity: Pareto per stratum O(n·(log n)^(d−2)) for d≤3;
BOS one sort/grouping pass per component O(n·log n) — trivial at 10⁴ rows on 4 GB.

---

## 6. Pareto filter specification (Stage-2 entry)

- **Precondition:** Stage-1 eligible (`apto`) only. Pareto never resurrects excluded rows.
- **Stratum:** exact stored `category` string after deterministic normalization only
  (trim, collapse whitespace, casefold). No semantic merging, no title parsing.
- **Objectives (≤3, all higher-is-better, existing fields only):**
  - O1 headroom amount = `suggested_price − display_price` (COP int; **proxy, not margin**)
  - O2 headroom ratio = `(suggested − display)/suggested` if `suggested > 0`, else missing
  - O3 displayed stock (only where non-null)
- **Tracks:** stock-known rows dominate over {O1,O2,O3}; stock-unknown rows over
  {O1,O2} flagged "stock unknown"; tracks never dominate each other; null never imputed.
- **Layers:** non-dominated sorting within stratum (L1 frontier, L2 after removing L1, …).
  Dominated products remain in later layers — Pareto never discards.
- **Within-layer order (operator-ratified preference, not literature):** layer ↑,
  headroom ratio ↓, headroom amount ↓, stock ↓, `sku` ↑ (byte order). Sensitivity:
  run amount-first vs ratio-first on the frozen snapshot and report overlap before locking.
- **Never objectives:** `display_price` level (no defensible monotonic direction),
  warehouse/store (no lead-time/return data to justify direction in v1).
- **Validation before adoption:** rerun byte-identical; layer/front sizes per stratum;
  singleton-stratum share; stock-unknown share; runtime/memory measured on target;
  sensitivity across {O1,O2,O3} / {O1,O3} / {O2,O3}.

---

## 7. Bakatá Opportunity Score (BOS) v1 — design proposal

### 7.1 Principle

Three **independent** indices 0–100, always shown as a triple `(O, C, R)` with gate
status — never collapsed into one number in v1. `O` higher = more prima-facie
potential; `C` higher = more trustworthy data; `R` higher = **riskier** (printed
wherever R appears). BOS ranks only within Stage-1 eligibility and never overrides a
gate. Missing component ⇒ index null (components still shown with reason codes);
no imputation, no silent renormalisation, no neutral 50.

### 7.2 Normalization (reproducible)

Population: latest observation per identity in the snapshot. Per component, basis =
rows with non-null raw component (N reported). Midrank percentile:
`PR(x) = 100 · ( #{j: x_j < x} + 0.5·#{j: x_j = x} ) / N_valid` [15]. Lower-is-better
uses `PR_inv` (PR of negated raw). Compute full precision (Decimal), round half-up to
2 dp at output. Absolute anchored transforms (not percentiles) for zero-inflated
components (completeness, coherence, duplicates), because percentiles of mostly-zero
distributions would label clean rows mediocre. Score carries snapshot id + basis N;
percentiles are snapshot-relative by design (documented, not "fixed").

### 7.3 Opportunity O (equal weights ¼, all-components-or-null)

| # | Component | Raw (today's fields) | Transform | Warning |
|---|---|---|---|---|
| O1 | Supply-depth proxy (**not demand** — label everywhere) | `display_stock` | PR(stock) | High stock may be supplier dead stock; validate post-launch; mandatory leave-one-out sensitivity. [EXT: own impressions→orders replaces this in a future major] |
| O2 | Headroom (displayed spread) | `r=(suggested−display)/suggested`, `suggested>0` else null; signed, unclipped | PR(r) (+ absolute-spread PR as diagnostic only) | Supplier suggestion ≠ achievable price; display ≠ confirmed cost. [EXT: confirmed landed cost → contribution margin] |
| O3 | Competition inverse (internal crowding) | count of rows sharing `(store, normalized_category)` | PR_inv(count) | Supplier-catalog crowding ≠ market competition. [EXT: external listing counts] |
| O4 | Differentiation (title-token rarity) | mean IDF over distinct title tokens (casefold, unicode alnum, drop <3 chars; `idf=ln((N+1)/(df+1))+1`); null if title empty | PR(mean-idf) | Specificity proxy, not proven differentiation. Tokeniser pinned in spec. [EXT: attribute completeness, media signals when stored] |

Non-informative rule: zero-variance component ⇒ marked `NON_INFORMATIVE` for that
snapshot, excluded with weights renormalised **and recorded in the run manifest**.

### 7.4 Confidence C (equal weights ¼, all-or-null) and Risk R

**C1 Freshness:** PR_inv(age_days of our latest observation) — label honestly as
*freshness of our observation*, never supplier freshness.
**C2 Completeness:** `100 × present/7` over `[sku,title,display_price,suggested_price,
display_stock,category,warehouse]` (0 counts present; validity separate).
**C3 Coherence:** % of applicable checks passed: (a) suggested≥display if both present;
(b) warehouse label seen ≥2× in store; (c) category seen ≥2× in store.
**C4 Duplicate inverse:** `100/(1+dup)`, `dup=(sku_group−1)+(title_group−1)` within
store, empty keys excluded (unique=100, one twin=50).

**R_v1 = mean(R2, R3)** — R1 (return/refusal propensity) is **NOT_MEASURABLE** today
(no outcomes data exist; any lexicon would be invented propensity) and is displayed as
such wherever R appears; construct-level absence is handled by versioned definition +
coverage badge, row-level absence makes the index null — never conflated.
**R2 Logistics opacity:** PR(−warehouse-count within store; missing warehouse = count 0).
**R3 Price-tier exposure:** PR(display_price). [EXT: R1 = matured category refusal rate]

Signal-reuse register (audit): stock→O1; prices→O2,C2,C3,R3; category→O3,C2,C3;
warehouse→C2,C3,R2; title→O4,C2,C4; sku→C2,C4. Cross-index agreement must never be
cited as corroboration (shared signals); report component correlations in validation.

### 7.5 Gates, ordering, versioning

Applied in order; the score never overrides a gate:

- **G0** Stage-1 eligibility (existing rules) — BOS computed for reporting, ranking only
  among survivors. Hard veto candidates to ratify with recorded rationale: price
  null/≤0, stock null/0, negative spread if suggested anchors Stage-2 pricing.
- **G1 Confidence floor `F_C`** (operator policy parameter; **not proposed here**):
  `C < F_C` or null ⇒ `INSUFFICIENT_EVIDENCE` regardless of O. Report minimum component
  beside C (a mean of 80 can hide a 20).
- **G2 Risk ceiling `F_R`** (operator parameter): `R > F_R` ⇒ `HIGH_RISK_REVIEW`;
  promotion needs named operator override logged with reason. Risk triggers review, not
  auto-discard.
- **Sort within eligible:** O desc, C desc, R asc, `(store, external_id)` asc.

Weights: equal in v1 (honest baseline pre-sales), *provided* the §8 sensitivity protocol
is run and published. AHP-lite within-index (≤4×4) is a future option only, with matrix
+ provenance published; consistency (CR<0.10) detects incoherent judgments, not wrong
ones. Versioning `BOS-major.minor.patch`: formula/tokeniser/coverage change ⇒ major;
weight/floor policy with rationale + sensitivity ⇒ minor; bugfix ⇒ patch. Scores from
different versions/snapshots never mix in one ranking.

### 7.6 Worked miniature example — **SYNTHETIC toy universe (not catalog data)**

Five invented single-store rows (percentiles over N=5 are coarse; production N≈10⁴).
Ages/titles invented. `r`=(suggested−display)/suggested; O3 crowding Hogar=3, Jardin=2;
O4 mean-idf `ln(6/(df+1))+1`; C1=PR_inv(age); C2=present/7; C3 coherence; C4 dup inverse.

| ID | O1 | O2 | O3 | O4 | **O** | C1 | C2 | C3 | C4 | **C** | R2 | R3 | **R_v1** |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 70 | 70 | 30 | 20 | **47.5** | 70 | 100 | 100 | 50 | **80.0** | 40 | 40 | **40.0** |
| B | 30 | 40 | 30 | 20 | **30.0** | 70 | 100 | 100 | 50 | **80.0** | 40 | 40 | **40.0** |
| C | 90 | 90 | 80 | 60 | **80.0** | 20 | 100 | 100 | 100 | **80.0** | 40 | 70 | **55.0** |
| D | 10 | 40 | 80 | 60 | **47.5** | 20 | 100 | 100 | 100 | **80.0** | 40 | 10 | **25.0** |
| E | 50 | 10 | 30 | 90 | **45.0** | 70 | 85.7 | 66.7 | 100 | **80.6** | 90 | 90 | **90.0** |

Reading (the point of triple+gates): D ties A on O but stock=0 ⇒ **G0-vetoed**. C tops O
but C1=20 (stale) hides inside C≈80 ⇒ G1 review, don't crown argmax. A/B carry C4=50
(duplicate suspicion) ⇒ dedup review. E: R=90 ⇒ G2 high-risk review.

---

## 8. Validation protocol (sensitivity & scenarios — adopt now)

1. **Threshold sweeps:** each numeric gate over observed-percentile grids (P5…P95 of
   that field); report pass counts, Jaccard overlap vs base, flip lists. Large unstable
   flip lists ⇒ fragile threshold ⇒ human-review band.
2. **OAT tornado:** vary one weight/gate at a time (×0.5/×2 renormalized as *tests*);
   rank inputs by median rank displacement + eligible-set overlap. Use ranking to decide
   what to *verify* (e.g. cost semantics), never to tune the winner.
3. **Two-way tables:** (spread×stock), (Confidence floor×Risk ceiling) cell counts/overlap.
4. **Scenarios:** coherent quantile bundles (*Observed-base* P50s, *Observed-stress*,
   *Observed-favourable* — labelled scenarios, not forecasts). Snapshot-to-snapshot
   change scenarios only when >1 snapshot exists.
5. **Seeded Monte Carlo (optional, later):** bootstrap/empirical quantiles only; log
   algorithm, library version, seed, N, definitions; report P5/P50/P95 + Spearman ρ vs
   base. Never sample pre-sales "demand" from invented distributions.

If the eligible set is stable across observed-range sweeps, criteria are robust;
otherwise the honest output is "borderline — needs human review / better data".

---

## 9. Data requirements matrix

| # | Input | Class | How obtained deterministically |
|---|---|---|---|
| 1 | Category breadth, warehouse counts, price-band crowding, spread, stock availability (§4) | **(i) Computable today** | Stored fields only; fixed bands in declared config |
| 2 | True acquisition mapping (`sale_price` payable? platform fee? increment & rounding; future raw capture) | **(ii) Operator-declared config** | Versioned written declaration. **Without it, no margin figure may be emitted** |
| 3 | Courier table: `F_out` zone×weight, `F_cod=a+b·P`, insurance, `F_ret`, settlement lag | **(ii)** | Operator transcribes dated carrier rate cards (structure per [R6][R7]); no live quoting |
| 4 | Packaging/handling; prepaid share + gateway tier (dated Bold/Wompi snapshots) | **(ii)** | Operator cost table with capture dates [R11][R12] |
| 5 | Scenario priors: `r` band 15–30% literature, `q`, CAC grid | **(ii) labelled scenarios** | Stored with citations/dates [R4][R5][R8]; outputs are break-evens, never measurements |
| 6 | Google Trends CO interest (candidate terms) | **(iii) External snapshot** | Manual web CSV + manifest {URL/params, geo, window, date/TZ, operator, SHA-256} |
| 7 | Meta Ads Library CO competitor activity | **(iii)** | Manual web searches `?country=CO`; screenshots/URL lists + date |
| 8 | TikTok Creative Center CO Top Ads/Products | **(iii)** | Manual logged sessions, region/period recorded |
| 9 | Mercado Libre CO listing/price context | **(iii) manual-only** | Manual observation manifest. No scraping, no Developer Program, no derived sales stats without §5.4 authorization |
| 10 | Refusal/return rates, paid freight/fees, CAC by campaign, repeat purchase | **(iv) Future sales** | Own order/settlement/ad records post-launch; replace priors with measurements |

Scoring contract: `score = f(snapshot_id, config_version, [frozen snapshot ids], [sales window id])` — no live external calls at scoring time.

---

## 10. Anti-patterns (explicitly forbidden)

1. **Arbitrary quotas** — top-X% cuts without capacity rationale; if a real capacity
   constraint exists (review hours, ad budget), derive N from it and state it.
2. **Weight tuning to force volumes** — adjusting weights until counts match a target
   destroys evidential meaning. Weights change only via elicitation/versioning with
   published sensitivity; volumes are reported, never targeted.
3. **Score laundering** — imputation, silent renormalisation, neutral-50 fills, blending
   O/C/R into one opaque number, presenting capture date as supplier freshness,
   suggested price as market price, or displayed price as cost.
4. **Survivorship/visibility bias** — only shown/passed products generate future sales
   data; log non-shown candidates with rejection reasons, recompute on fresh snapshots,
   never permanent-blacklist.
5. **Duplicate flooding, relativity laundering, false precision** — dedupe review (C4);
   always show raws + snapshot basis; near-gate products are a review band (§8 flips).

---

## 11. Roadmap (implementation order)

| Phase | Deliverable | Depends on |
|---|---|---|
| **P0 (in course)** | Persistence fix (utf8mb4 migration + VALUES() writer, bypass removed) + first successful evaluation on stored catalog + live counts in `#bk-prequal` | Gen10/Gen11 sequence, DBA-gated ALTER |
| **1** | BOS v1 computed as **reporting only** (O/C/R triple + gates as flags) over Stage-1 survivors; Pareto layers + lexicographic queue in the funnel data contract (A3 surface) | P0 green; joint APTO-rate measurement to retire `provisional` on Stage-1 thresholds |
| **2** | Sensitivity protocol (§8) executed on the real snapshot; operator decides `F_C`/`F_R` and lexicographic order with published flip/overlap evidence | Phase 1 outputs |
| **3** | Stage-2 profitability **descriptors + break-evens** with operator-declared config (acquisition mapping, courier table, fees, scenario grid); emit `r*`/`CAC_max`, never a single margin claim | Operator declarations (§9 ii) |
| **4** | Stratified Pareto queue becomes the review worklist; fixed shortlist-only external snapshots (Trends/Meta/TikTok/ML manual, manifest+hash) inform C/R components as *flags*, not scores | Operator hours budget |
| **5** | After ≥12 monthly buckets of matured COD sales: ABC/XYZ (pre-registered conventions), replace scenario priors with measured `r/q/CAC/freight`; only then re-evaluate bandits (§2.5 triggers) and choice-based assortment models | Real sales history |

Deferred explicitly: Trends official API (alpha), Meta API for CO commercial (out of
scope), Mercado Libre Developer Program, any scraping, any paid signal vendor, sampled
TOPSIS/VIKOR/PROMETHEE engines, per-product AI scoring.

---

## 12. Decision log

- **Adopt now:** deterministic sensitivity protocol (§8); BOS triple as reporting (Phase 1);
  stratified Pareto layers + lexicographic queue as Stage-2 entry (§6); snapshot-manifest
  discipline for any external signal (§4, §9).
- **Adapt/defer:** fixed-reference TOPSIS as Stage-3 sensitivity comparator; AHP only for a
  small criteria-weight workshop; VIKOR R_i worst-shortfall diagnostic only under fixed scales.
- **Reject now:** classic sample-relative TOPSIS/VIKOR/PROMETHEE/ELECTRE engines at 10k;
  assortment optimizers (no estimable choice model); ABC/XYZ and bandits pre-sales;
  live-query scoring from any external source.
- **Operator decisions pending (not literature-derived):** `F_C`/`F_R` floor/ceiling values;
  lexicographic order (ratio-first vs amount-first); objective set {O1,O2,O3} vs subsets;
  stock-unknown track placement; cost-config declarations (§9 ii).

---

## Sources

Methodology (A): [S1] Heger & Klein (2024) assortment review, OR Spectrum — https://link.springer.com/article/10.1007/s00291-024-00752-4 · [S2] Rusmevichientong & Topaloglu (2012) MNL assortment, Oper. Res. — https://pubsonline.informs.org/doi/10.1287/opre.1120.1063 · [S4] Fisher & Vaidyanathan, demand estimation under substitution — https://faculty.wharton.upenn.edu/wp-content/uploads/2012/07/Demand-estimation---assortment-optimization.pdf · [S5] Gallego & Topaloglu (2014) constrained nested-logit NP-hard — https://people.orie.cornell.edu/huseyin/publications/nested_const.pdf · [S6] Leitner et al. (2024) exact assortment — https://pubsonline.informs.org/doi/10.1287/ijoc.2022.0262 · [S7] Oracle Retail Assortment & Space Optimization docs — https://docs.oracle.com/en/industries/retail/assortment-space-optimization/23.2.301.0/spoug/assortment-and-space-optimization.htm · [S10] Sałabun et al. (2020) MCDA benchmark, Symmetry 12(9):1549 — https://www.mdpi.com/2073-8994/12/9/1549 · [S11] Ishizaka & Labib (2011) AHP review — https://doi.org/10.1016/j.eswa.2011.04.143 · [S12] AHP consistency indices review — https://www.mdpi.com/2227-7390/10/8/1206 · [S13] Tu & Wu (2023) AHP rank reversals — https://doi.org/10.1007/s10479-023-05278-6 · [S15] Shyur & Shih (2024) TOPSIS rank reversal, Informatica 35(4) — https://www.informatica.vu.lt/journal/INFORMATICA/article/1356/text · [S16] TOPSIS comprehensive guide — https://doi.org/10.54517/ssd.v1i1.2220 · [S17] García-Cascales & Lamata (2012) rank reversal TOPSIS — https://doi.org/10.1016/j.mcm.2008.06.019 · [S18] Opricovic & Tzeng (2004) VIKOR — https://sciencedirect.com/science/article/pii/S0377221703000201 · [S20] Chen et al. (2018) PROMETHEE O(q·n·log·n), Omega 76 — https://doi.org/10.1016/j.omega.2017.04.003 · [S21] Figueira et al. (2013) ELECTRE overview — https://onlinelibrary.wiley.com/doi/10.1002/mcda.1482 · [S22] Emmerich & Deutz (2018) multiobjective tutorial — https://pmc.ncbi.nlm.nih.gov/articles/PMC6105305/ · [S23] Wan et al. (2025) skyline on massive data — https://link.springer.com/article/10.1007/s41019-024-00259-6

Unit economics & sources (B): [R1] Rework unit economics — https://resources.rework.com/libraries/ecommerce-growth/unit-economics-for-ecommerce · [R2] https://nichedropshipping.com/dropshipping-pricing-strategy · [R3] https://dropshipping.chat/dropshipping-profit-margin-guide · [R4] Dropi official COD blog — https://dropi.co/blog/pago-contra-entrega-colombia · [R5] AndreyBusiness Dropi commissions/COD — https://andreybusiness.com/colombia/blog/comisiones-dropi-cuanto-cobra-por-cada-pedido · [R6] Probability courier comparison — https://probabilityecommerce.com/blog/interrapidisimo-vs-servientrega-vs-coordinadora · [R7] Probability Servientrega costs — https://probabilityecommerce.com/blog/cuanto-cuesta-envio-servientrega-colombia · [R8] Probability returns calculator — https://probabilityecommerce.com/calculadora-devoluciones · [R9] Fufills COD RTO benchmarks — https://fufills.com/en/how-to-reduce-rto-cod · [R10] trade.gov Colombia eCommerce guide (retracto) — https://www.trade.gov/country-commercial-guides/colombia-ecommerce · [R11] Bold tariffs — https://bold.co/tarifas · [R12] Wompi docs — https://docs.wompi.co/en/docs/colombia/jumpseller-plugin/ · [R13] CCCE 2025-I report — https://ccce.org.co/noticias/informe-trimestral-del-comercio-electronico-en-colombia-2025-i · [R14] MinTIC Observatorio — https://observatorioecommerce.mintic.gov.co/797/articles-428123_Article.pdf · [R15] EasySell COD Colombia — https://easysellapp.com/tr/blogs/wiki/colombia-ecommerce-cod-contraentrega-shopify-market-entry-2026 · [G1] Google Trends help (sampling/noise) — https://support.google.com/trends/answer/4365533 · [G2] Trends API alpha announcement — https://developers.google.com/search/blog/2025/07/trends-api · Meta Ads Library — https://www.facebook.com/ads/library/?country=CO and API scope https://business.facebook.com/business/help/2405092116183307 · TikTok Creative Center — https://ads.tiktok.com/business/creativecenter · Mercado Libre developers — https://developers.mercadolibre.com.co/en_us/design-considerations/items-and-searches and terms §5.4/§7.6 via https://global-selling.mercadolibre.com/devsite/mercado-libre-global-selling-developer-terms-and-conditions

Score/bandits/sensitivity (C): [1] ISM ABC analysis — https://www.ism.ws/logistics/inventory-management-analysis · [2] Vantegrate ABC — https://vantegrate.com/en/glossary/abc-inventory-analysis · [3] InventoryPath ABC/XYZ — https://www.inventorypath.com/abc-is-half-the-matrix-xyz-analysis-demand-variability · [4] Solvoyo ABC/XYZ — https://www.solvoyo.com/blogs/dont-mistake-simple-for-simplistic-in-supply-chain-planning · [5] DesignRounds bandits — https://designrounds.in/learn/multi-armed-bandits · [6] Lambdian bandits — https://lambdian.com/learn/machine-learning/multi-armed-bandits · [7] TechnoLynx off-policy evaluation — https://www.technolynx.com/post/why-off-policy-evaluation-doesn-t-generalize-to-unrelated · [8] Li et al. (2012) contextual bandits offline — https://proceedings.mlr.press/v26/li12a/li12a.pdf · [9] Vernade et al. (2017) delayed conversions — https://www.auai.org/uai2017/proceedings/papers/137.pdf · [10] Chapelle (2014) via delayed-feedback correction — https://arxiv.org/html/2002.02068.pdf · [11] Yang et al. delayed feedback — https://arxiv.org/pdf/2012.03245 · [12] Analytica sensitivity — https://analytica.com/decision-technologies/sensitivity-analysis · [13] CASRAI tornado DSA — https://casrai.org/guides/tornado-diagram-sensitivity-analysis · [14] Statistics Fundamentals Monte Carlo — https://statisticsfundamentals.com/statistics-and-probability/monte-carlo-simulation · [15] CASRAI percentile rank — https://casrai.org/guides/how-to-calculate-percentile-from-rank · [16] AHP-TOPSIS credit risk (Saaty CR) — https://digitalrepository.unm.edu/cgi/viewconf.cgi?article=4084&context=nss_journal · [17] Gerrits MCDA — https://pgerrits.com/vault/methods/analysis/multi-criteria-analysis · [18] Ishizaka (2014) AHP-K-Veto — https://pure.port.ac.uk/ws/files/1374389/ISHIZAKA_2014_cright_IJPE_New_AHP_based_approaches_for_Multi_Criteria_Inventory_Classification.pdf · [19] MDPI MCDA methods — https://www.mdpi.com/2076-3417/16/14/7269 · [20] Scribbr survivorship bias — https://www.scribbr.com/research-bias/survivorship-bias

Local grounding: `docs/intelligence-dropify-catalog.md:18` (spread ≠ margin; stock ≠ fresh; capture date ≠ provider update; completeness unproven); `docs/market-intelligence.md:70` (no GTIN/brand).
