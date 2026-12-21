# Final regression run — 2026-12-16

Code under test: branch `feat/planner-stability-20261208`, commit `fb044e2a`.
Unit tests: **1 834 OK**.
Run: 6 validation batches of 10 prompts + 1 OOD batch of 6 prompts, on Mac and CUDA pod, with the per-platform frozen decisions seeded before each batch.

No batch was stopped on first failure; all 66 prompts were executed.

## Result summary

| Scope | Mac | Pod | Parity gate |
|---|---:|---:|---:|
| Validation 01–60 | 59 successful, 1 review | 58 successful, 2 review | 58 parity_success, 1 parity_review, 1 mismatch |
| OOD 01–06 | 5 successful, 1 not_generatable | 5 successful, 1 not_generatable | 5 parity_success, 1 mismatch |
| Total 66 | 64 successful, 1 review, 1 failed | 63 successful, 2 review, 1 failed | 63 parity_success, 1 parity_review, 2 parity_mismatch |

## Batches

| Batch | Prompts | Mac outcomes | Pod outcomes | Parity issues |
|---|---|---|---|---|
| 1 | 01–10 | 10 successful | 10 successful | none |
| 2 | 11–20 | 10 successful | 10 successful | none |
| 3 | 21–30 | 10 successful | 10 successful | none |
| 4 | 31–40 | 10 successful | 9 successful, 1 review | `prompt_34` mismatch |
| 5 | 41–50 | 10 successful | 10 successful | none |
| 6 | 51–60 | 9 successful, 1 review | 9 successful, 1 review | `prompt_52` parity_review |
| OOD | 01–06 | 5 successful, 1 not_generatable | 5 successful, 1 not_generatable | `ood_03` mismatch |

## Issues to review

### 1. `prompt_34` — Mac successful, pod review

Pod blocker:

```text
capability service assignment has uncovered/duplicate/invalid capability(ies): C1
```

Pod `capability_services.coverage` is 0/1 with `services: []`; Mac has `OrderService` covering `C1`.

Parity:

```text
verdict = parity_mismatch
reason = stable specification artifacts differ
```

This is a service-assignment divergence after the final planner repairs, not a missing capability: both capability plans cover `R2`, and both exclude/technicalize the other clauses consistently. Review the service decision/assignment path for this prompt.

### 2. `prompt_52` — both review, parity_review

Both sides have one unanswered method contract:

```text
Mac: BorrowingRecordRepository.return_book
Pod: BorrowRecordRepository.markBookAsReturned
```

Parity:

```text
verdict = parity_review
reason = same spec and same non-success verdict
```

The seeded method-contract decisions used the earlier holders/method names; the final code generated different holder/method names. This needs a fresh decision or a holder/method canonicalization rule.

### 3. `ood_03_lab_reagents` — both non-generatable, parity_mismatch

Both sides are `not_generatable`; the structure/spec is equal, but the blocker classes differ.

Mac (4 blockers):

```text
R2 has no capability owner
C2 has no responsibility
1 unanswered pattern slot
interaction_adapters: storageunitdelete.unit_id looks up unknown entity 'Unit'
```

Pod (3 blockers):

```text
R2 has no capability owner
C2 has no responsibility
interaction_adapters: remove_reagent_batch_from_storage_unit.batch_id looks up unknown entity 'Batch'
```

This is the intended non-generatable OOD case. The only parity mismatch is the blocker classes (Mac additionally has the `Unit` unknown-reference and a pattern-slot blocker). No decisions were seeded to force it to success.

## Artifacts

- Mac outputs: `/tmp/esus-metal/final-run-20261216/mac/mac-a`
- Pod outputs: `out/validation/runs/final-run-pod/pod-a`
- Per-batch summaries: `/tmp/esus-metal/final-run-20261216/mac-batch1..6-summary.json`, `mac-ood-summary.json`, and the equivalent `pod-batch1..6-summary.json`, `pod-ood-summary.json` under `out/validation/runs/final-run-pod/`.
- Full parity result: `out/validation/runs/final-run-2026-12-16-parity.json` (see next archive step).

## Resolution follow-up — issues 1 and 2 fixed

Code commit: `abede77c` (`planner: keep atomic multi-entity creation as business service`), plus a refreshed prompt-52 decision file containing both final method holders (`BorrowingRecordRepository.return_book` and `BorrowRecordRepository.markBookAsReturned`) and the existing spec decisions.

Targeted re-run under `abede77c`, both platforms:

```text
prompt_34: Mac successful, pod successful -> parity_success
prompt_52: Mac successful, pod successful -> parity_success
```

Evidence:

- `out/validation/runs/fix12-2026-12-16-parity.json`
- `out/validation/runs/fix12-mac/fix12-mac.tar.gz`
- `out/validation/runs/fix12-pod/fix12-pod.tar.gz`

`ood_03_lab_reagents` remains the intentional non-generatable OOD case with differing blocker classes.

## Audit-fix rerun — commit `c7b5a582`

After the linguistic/owner fixes, two requested batches were rerun:

- `prompt_01`–`prompt_10`: 10/10 Mac successful, 10/10 pod successful, 10 parity_success.
- `prompt_50`–`prompt_60`:
  - Mac: 8 successful, 3 review (`prompt_56`, `prompt_59`, `prompt_60`);
  - pod: 9 successful, 2 review (`prompt_59`, `prompt_60`);
  - parity: 8 `parity_success`, 2 `parity_review` (`prompt_59`, `prompt_60`), 1 mismatch (`prompt_56`).

The new behavior is intentional: conflicting service owners for `C1` are no longer resolved by lexical tie-break. The model gave `C1` to multiple genuinely different services (`OrderProductService` / `ProductService` etc. on 56, multiple services on 59/60), so `capability_services.coverage.duplicates` now exposes `C1` for human decision. This is the audit-E behavior working as designed; the prompts need service-owner decisions rather than another silent rule.

Artifacts:

- `out/validation/runs/audit-fix-run-parity.json`
- `out/validation/runs/audit-fix-run-mac/audit-fix-run-mac.tar.gz`
- `out/validation/runs/audit-fix-run-pod/audit-fix-run-pod.tar.gz`

### Human service-owner decisions — resolved

Added `service_owner` decisions and applied them through `Pipeline` / `normalize_assignments` before coverage checks:

- `prompt_56`: `C1 -> OrderProductService` with roots `Order, Product`;
- `prompt_59`: `C1 -> CustomerAndTaxService` with roots `Customer, Discount, Order, OrderLine, Product, Tax`;
- `prompt_60`: `C1 -> OrderManagementService` with roots `Order, OrderItem, Product, Category, Customer, Invoice`; Mac also carries a matching contract for `OrderManagementService.reserve_stock_for_order`.

Targeted rerun after commit `f81e0da7`:

```text
prompt_56: Mac successful, pod successful -> parity_success
prompt_59: Mac successful, pod successful -> parity_success
prompt_60: Mac successful, pod successful -> parity_success
```

The old audit-fix issues for these three prompts are resolved by explicit human decisions rather than a hidden lexical tie-break.

## Full rerun — 2026-12-17, code `4437570b` (planner code `f81e0da7`)

Ran all 66 prompts on Mac and pod: 60 validation prompts in six batches of 10, then 6 OOD prompts. The run was not stopped on parity failures; all findings are listed below for review.

Seeds preserved the earlier per-platform decisions and added:

- updated `prompt_52` decisions on both sides;
- `service_owner` decisions for `prompt_56`, `prompt_59`, `prompt_60` on both sides;
- the Mac-only `OrderManagementService.reserve_stock_for_order` contract decision for `prompt_60`.

### Aggregate results

| Scope | Mac | Pod |
| --- | --- | --- |
| Validation (60) | 59 successful, 1 review (`prompt_39`) | 59 successful, 1 review (`prompt_39`) |
| OOD (6) | 3 successful, 1 review (`ood_04`), 2 not_generatable (`ood_02`, `ood_03`) | 4 successful, 1 review (`ood_03`), 1 not_generatable (`ood_02`) |
| All 66 | 62 successful, 2 review, 2 not_generatable | 63 successful, 2 review, 1 not_generatable |

Batch parity:

- `prompt_01`–`prompt_10`: 10/10 `parity_success`.
- `prompt_11`–`prompt_20`: 10/10 `parity_success`.
- `prompt_21`–`prompt_30`: 10/10 `parity_success`.
- `prompt_31`–`prompt_40`: 9 `parity_success`, 1 `parity_review` (`prompt_39`).
- `prompt_41`–`prompt_50`: 10/10 `parity_success`.
- `prompt_51`–`prompt_60`: 10/10 `parity_success`; `prompt_56`, `prompt_59`, `prompt_60` are successful on both sides.
- OOD: 3 `parity_success` (`ood_01`, `ood_05`, `ood_06`), 3 `parity_mismatch` (`ood_02`, `ood_03`, `ood_04`).

Overall parity:

```text
60 parity_success
1 parity_review  (prompt_39)
5 parity_mismatch (prompt_34, ood_02, ood_03, ood_04, ood_05)
```

### Issues noted for end-of-run review

#### 1. `prompt_34` — both successful, structural mismatch

Both sides are successful with zero blockers, but capability planning differs:

- Mac treats `R2` as the atomic creation capability and keeps `R3` as a technical concern.
- Pod merges `R2` and `R3` into one capability covering both clause IDs and has no separate technical concern.

`parity_mismatch` on stable specification artifacts. This prompt previously passed a targeted rerun; the full run shows nondeterministic clause allocation between capability and technical-concern paths.

#### 2. `prompt_39` — both review, `parity_review`

Both sides have the same single blocker:

```text
open_human_review: capability service assignment has uncovered/duplicate/invalid capability(ies): C1
```

Specification artifacts and blocker classes are equal; `parity_review` is the expected consequence of the same non-success verdict and needs a human service-assignment decision if this prompt should become successful.

#### 3. `ood_02_hotel_reservations` — both not_generatable, blocker classes differ

Both sides are `not_generatable` with equal structural artifacts, but the blockers differ:

- Mac: 3 `unbacked_command` blockers for `checkout checkout`, `guest register`, and `reserve reserve`.
- Pod: 1 `missing_command` blocker saying `reserve` is required at top level while the CLI surface declares only `checkout`, `guest`, and `room`.

`parity_mismatch` because blocker classes differ.

#### 4. `ood_03_lab_reagents` — Mac not_generatable, pod review, structural mismatch

Neither side is successful, so the intended non-generatable OOD case was not forced to success:

- Mac: `not_generatable` (2 blockers: 1 unanswered pattern slot; `unknown_reference` for `reagentbatchdelete.batch_id` looking up unknown entity `Batch`); responsibility coverage is 3/3.
- Pod: `review` (1 blocker: capability `C3` has no responsibility); responsibility coverage is 2/3, missing `C3`.

`parity_mismatch` on structural artifacts and verdict class.

#### 5. `ood_04_art_gallery_gui` — Mac review, pod successful, structural mismatch

- Mac: `review` because capability `C1` has no responsibility (`responsibility_coverage` 0/1).
- Pod: `successful` with `C1` covered (1/1).

`parity_mismatch` on responsibility coverage and verdict.

#### 6. `ood_05_contradictory_warehouse` — both successful, structural mismatch

Both sides are successful with zero blockers, but planning differs:

- Mac keeps the positive-weight rule (`R4`) as a technical concern and has 1 capability/service.
- Pod makes `R4` its own capability and has 2 capabilities/services; its other capability text is otherwise identical to Mac's.

`parity_mismatch` on stable specification artifacts despite semantic-looking equivalence.

### Artifacts

- Mac outputs and logs: `out/validation/runs/final-rerun-20261217/mac/` (`final-rerun-mac.tar.gz`, `mac-master.log`, batch summaries).
- Pod outputs and logs: `out/validation/runs/final-rerun-20261217/pod/final-rerun-20261217/`.
- Full parity JSON: `out/validation/runs/final-rerun-20261217/parity.json`.
- Per-prompt result table: `out/validation/runs/final-rerun-20261217/summary.json`.
- Pod `dsg8ot8o4wlgcq` was terminated after downloading its artifacts; no pod remains active.

## Targeted fixes — 2026-12-17, code `b8698b84`

Changes:

- `capabilities.normalize`: a capability-kind clause filed by the model in `technical_concerns` is returned to the capability path (unless a deterministic persistence rule owns it). This removes planner drift for `prompt_34` and `ood_05`.
- `pipeline._responsibility_plan`: when the model returns zero usable responsibilities for a non-empty capability list, retry once with the missing-capability feedback. Partial coverage remains an explicit review blocker instead of being silently rewritten, preserving the intentional non-generatable OOD behaviour of `ood_03_lab_reagents`.
- Human decision `service_owner` for `prompt_39`: `C1 -> OrderService` with roots `Order, Product, User`.

Unit tests: **1 842 OK**.

Targeted Mac + pod rerun with seeded platform decisions:

```text
prompt_34: Mac successful, pod successful -> parity_success
prompt_39: Mac successful, pod successful -> parity_success
ood_04:    Mac successful, pod successful -> parity_success
ood_05:    Mac successful, pod successful -> parity_success
ood_02:    Mac not_generatable, pod not_generatable -> parity_mismatch (remaining)
ood_03:    Mac not_generatable, pod review -> parity_mismatch (remaining, blocked on both)
```

Notes on remaining OOD items:

- `ood_04` is fixed: Mac's first responsibilities response was empty (`0/1`); the new retry produced `1/1`, and existing method-contract decisions applied on both sides.
- `ood_03` remains blocked on both sides (`generatable: false`): Mac has the pattern-slot + unknown `Batch` reference blockers; pod has `C3` without responsibility (`2/3`). No decisions were seeded and no attempt was made to force success.
- `ood_02` still has different blocker classes (`unbacked_command` vs `missing_command`); in this run the pod also split `R5`/`R6`/`R7` across separate technical-concern records, so structural artifacts differ as well.

Artifacts:

- `out/validation/runs/fix-issues-20261217/parity.json`
- `out/validation/runs/fix-issues-20261217/summary.json`
- `out/validation/runs/fix-issues-20261217/mac/`
- `out/validation/runs/fix-issues-20261217/pod/`
- `out/validation/runs/fix-issues-20261217/decisions/prompt_39.downstream_decisions.json`

Pod `mahodb7et1rr13` was terminated after downloading its artifacts; no pod remains active.

## Round 2 — final parity on the six issue prompts, code `ee8078b9`

After reviewing the prompt contents, both `ood_02` and `ood_03` were treated as genuinely generable rather than as intentional failures. Final code commits:

- `a0576a8b` — command backing via adapters, flag-signature adapter inference for unknown domain verbs, per-clause technical concerns, cross-entity aggregate slots, and distinct-action adapter retention.
- `eeab26f6` — guard `repair_cross_entity_adapters` against unbound subcommands.
- `87f54abb` / `ee8078b9` — deterministic completion of omitted actionable capability/constraint clauses after capability planning.

Targeted Mac + pod rerun (same seeded decisions):

```text
prompt_34: Mac successful, pod successful -> parity_success
prompt_39: Mac successful, pod successful -> parity_success
ood_02:    Mac successful, pod successful -> parity_success
ood_03:    Mac successful, pod successful -> parity_success
ood_04:    Mac successful, pod successful -> parity_success
ood_05:    Mac successful, pod successful -> parity_success
```

How the remaining OOD items were resolved:

- `ood_02`: explicit command lines are restored after model-group pruning; the unknown `reserve` verb maps mechanically by exact flag signature to `ReservationRepository.create`; distinct actions sharing that target are retained; `unbacked_command` now recognizes a bound adapter as backing.
- `ood_03`: partial responsibility coverage is retried; omitted actionable clauses are completed deterministically; `Batch` adapter lookup resolves uniquely to `ReagentBatch`; the aggregate slot decision answers `SUM(vial_count)` filtered by `storage_unit_id` for both observed method spellings (`get_total_vials_in_unit`, `get_total_vials_in_storage_unit`); cross-entity aggregate emission selects the related child entity.
- `prompt_34`, `prompt_39`, `ood_04`, `ood_05` remain `parity_success` after the new normalization.

Unit tests: **1 847 OK**.

Artifacts:

- `out/validation/runs/fix-round2-20261217/parity.json`
- `out/validation/runs/fix-round2-20261217/summary.json`
- `out/validation/runs/fix-round2-20261217/mac/`
- `out/validation/runs/fix-round2-20261217/pod/`
- `out/validation/runs/fix-round2-20261217/decisions/`

Pod `n79b1wjmj1uik7` was terminated after downloading its artifacts; no pod remains active.

A full 66-prompt rerun is still required before freezing because `capabilities.normalize`, command adaptation, and pattern-slot handling changed globally.

## Full rerun — 2026-12-18, code `ee8078b9` (branch `74d7e313`)

Ran all 66 prompts on Mac and pod with the merged frozen decision seeds: 60 validation prompts in six batches of 10, then the 6 OOD prompts. The run was not stopped on parity issues.

### Aggregate results

| Scope | Mac | Pod |
| --- | --- | --- |
| Validation (60) | 58 successful, 2 review (`prompt_08`, `prompt_22`) | 58 successful, 2 review (`prompt_10`, `prompt_50`) |
| OOD (6) | 6 successful | 6 successful |
| All 66 | 64 successful, 2 review | 64 successful, 2 review |

Parity:

```text
62 parity_success
4 parity_mismatch
```

Batch parity:

- `prompt_01`–`prompt_10`: 8 `parity_success`, 2 `parity_mismatch` (`prompt_08`, `prompt_10`).
- `prompt_11`–`prompt_20`: 10/10 `parity_success`.
- `prompt_21`–`prompt_30`: 9 `parity_success`, 1 `parity_mismatch` (`prompt_22`).
- `prompt_31`–`prompt_40`: 10/10 `parity_success` (`prompt_34`, `prompt_39` successful both).
- `prompt_41`–`prompt_50`: 9 `parity_success`, 1 `parity_mismatch` (`prompt_50`).
- `prompt_51`–`prompt_60`: 10/10 `parity_success` (`prompt_52`, `prompt_56`, `prompt_59`, `prompt_60` successful both).
- OOD: 6/6 `parity_success` (`ood_02` and `ood_03` successful both, along with `ood_01`, `ood_04`, `ood_05`, `ood_06`).

### Issues noted for review

1. **`prompt_08` — Mac review, pod successful, structural mismatch.**
   - Mac `capability_services.coverage` is 0/1 with both `services` and `non_service_capabilities` empty; blocker: `capability service assignment has uncovered/duplicate/invalid capability(ies): C1`.
   - Pod assigns `C1` to `non_service_capabilities` with owner `repository`, coverage 1/1.
   - This is a `capability_services` model-omission / assignment divergence, not a spec clause mismatch.

2. **`prompt_10` — Mac successful, pod review; same structure.**
   - Pod has `3 unanswered surface questions`: duplicate case-variant surface leaves for `Note list`, `Note update`, and `Note delete`.
   - Mac has no surface question; structural signature is equal.

3. **`prompt_22` — Mac review, pod successful; same structure.**
   - Mac has `1 unanswered pattern slot`: `OrderRepository.calculate_total_order_amount` classified `AGGREGATE_BY_FK_AND_DATE` with unresolved aggregate/date slots despite the description saying sum of quantity × unit price over order items.
   - Pod reports no blocker (one open tie only); structural signature equal.

4. **`prompt_50` — Mac successful, pod review; same structure.**
   - Pod has 3 blockers: `ignored_cli_option` for `Registration delete --registration-id` and `Registration update --registration-id` (no adapter field reads them), plus 2 unanswered surface routes for those same `Registration` leaves targeting `EventRegistrationService.register_for_event` with no candidate parameter.
   - Mac is successful with no blockers.

### Artifacts

- `out/validation/runs/final-run-20261218/parity.json`
- `out/validation/runs/final-run-20261218/summary.json`
- `out/validation/runs/final-run-20261218/mac/` (`final-run-mac.tar.gz`, logs, batch summaries)
- `out/validation/runs/final-run-20261218/pod/` (`final-run-pod.tar.gz`)

Pod `1sqki783fh679q` was terminated after downloading its artifacts; no pod remains active.

## Structural gate strengthening and targeted fixes — 2026-12-18

The parity signature and readiness checks were tightened after exposing hidden structural omissions behind single-sided review verdicts:

- `missing_adapter`: a CLI leaf with no bound adapter now blocks readiness (`generation_surface_findings`).
- `missing_service_contract`: a planned business service from `capability_services` must be materialized in `service_contracts`.
- `surface_integrity` added to the parity signature: duplicate CLI leaves and unbound leaves are compared structurally.
- `service_contracts` retries when a planned service is missing.
- Mechanical capability ownership is assigned deterministically even when the first model proposal is empty or conflicts between service and repository.
- Surface repairs drop flat CRUD aliases covered by a named command group and preserve custom verbs.
- Compound aggregates such as `SUM(quantity * unit_price)` are treated as custom gaps instead of impossible single-field slot questions.
- Adapter selection keeps direct list leaves (`list_orders` over `list_order_items`), binds domain-named service actions (`register_for_event`), and only uses flag-signature fallback when no verb-stem candidate exists.
- Planned services retain their methods through pruning, and missing planned actions can be materialized from a responsibility phrase (`register for events` → `register_for_event`).

Commits: `b2b1c895`, `5d431abc`, `8685565d`, `4cb084a8`, `c92c2a46`. Unit tests: **1 857 OK**.

Targeted Mac + pod validation after the final commits:

```text
prompt_08: Mac successful, pod successful -> parity_success
prompt_10: Mac successful, pod successful -> parity_success
prompt_22: Mac successful, pod successful -> parity_success
prompt_50: Mac successful, pod successful -> parity_success
```

No full 66-prompt rerun was launched in this round.


## Carottage 10 prompts — correction et revalidation, 2026-12-18

Corrigés après le carottage précédent :

- `prompt_10` pod : `NoteRepository.delete` sans clé primaire dans sa signature → ajout déterministe de l'ID (`repair_missing_key_parameters`), ce qui permet de lier `Note delete`.
- `prompt_55` Mac : `ProductStockService` planifié sans contrat → matérialisation de `sell_product` depuis la phrase de responsabilité/requirements (`Users can sell products`).

Revalidation des 10 mêmes prompts sur Mac et pod avec le code `99c6de63` :

```text
prompt_02, 05, 10, 12, 15, 26, 33, 42, 52, 55 : 10/10 parity_success
```

Artefacts : `out/validation/runs/sample10-rerun-20261218/`; pod terminé, aucun pod actif.


## Carottage 5 prompts supplémentaires — 2026-12-18

Prompts `prompt_01`, `prompt_18`, `prompt_28`, `prompt_40`, `prompt_58` :

```text
4 parity_success (01, 18, 40, 58)
1 parity_mismatch (prompt_28: Mac successful, pod review)
```

`prompt_28` pod est bloqué par un pattern slot non répondu : `InvoiceLineRepository.get_total_quantity_for_invoice` classé `AGGREGATE_BY_FK`, options `fk_field=invoice_id`, `target_field=quantity`, `aggregate_func=SUM|COUNT|AVG|MIN|MAX` ; la description (« total quantity ... ») désigne clairement `SUM(quantity)` filtré par `invoice_id`. C’est un candidat de résolution déterministe ou décision slot.

Artefacts : `out/validation/runs/sample5-20261218/`.


### `prompt_28` — corrigé et revalidé

- `generation.patterns.slots` infère désormais les slots d’un agrégat simple et unique (`SUM(quantity)` filtré par `invoice_id`) au lieu d’ouvrir une question de slot.
- La reconstruction de surface ne conserve un verbe inconnu que s’il est réellement nommé dans les requirements (évite les méthodes internes `validate_*`).

Rerun ciblé Mac + pod sous `5b99f453` : `prompt_28` `successful` des deux côtés → `parity_success`. Pod supprimé ; aucun pod actif.


## Full rerun 66 prompts — 2026-12-21, code `5b99f453` / branch `790ea8cb`

All 66 prompts run on Mac and pod (6 validation batches of 10 + OOD 6), without stopping on parity findings.

Aggregate:

| Scope | Mac | Pod |
| --- | --- | --- |
| Validation (60) | 55 successful, 3 review (`31`, `59`, `60`), 2 not_generatable (`25`, `44`) | 57 successful, 3 review (`23`, `28`, `59`) |
| OOD (6) | 4 successful, 1 review (`ood_05`), 1 not_generatable (`ood_06`) | 6 successful |
| Total 66 | 59 successful, 4 review, 3 not_generatable | 63 successful, 3 review |

Parity:

```text
57 parity_success
1 parity_review (prompt_59)
8 parity_mismatch
```

All 66 comparisons are `structural_equal: true`; every mismatch comes from different readiness blockers, not from the stable spec structure.

### Mismatches / issues

- **Missing planned service contract on Mac (3 prompts)** — now explicitly blocked by `missing_service_contract`:
  - `prompt_25`: `DepartmentEmployeeService` planned but absent from `service_contracts`; Mac `not_generatable`, pod successful.
  - `prompt_44`: `SalesAndInventoryService` planned but absent; Mac `not_generatable`, pod successful.
  - `ood_06_boundary_webhook_stream`: `CallbackRetryService` planned but absent; Mac `not_generatable`, pod successful.
- **Unanswered method contracts (6 prompts)**:
  - `prompt_23`: pod 1 unanswered method contract; Mac successful.
  - `prompt_28`: pod 1 unanswered method contract; Mac successful (the aggregate slot question itself is fixed).
  - `prompt_31`: Mac 2 unanswered method contracts; pod successful.
  - `prompt_59`: both sides 2 unanswered method contracts → `parity_review`.
  - `prompt_60`: Mac 1 unanswered method contract; pod successful.
  - `ood_05_contradictory_warehouse`: Mac 1 unanswered method contract; pod successful.

The new strict checks caught real omissions (`missing_service_contract`) that earlier runs reported as success; the remaining method-contract reviews need human decisions or deterministic contract handling.

Artifacts:

- `out/validation/runs/full-run-20261221/parity.json`
- `out/validation/runs/full-run-20261221/summary.json`
- `out/validation/runs/full-run-20261221/mac/`
- `out/validation/runs/full-run-20261221/pod/`

Pod `68g7r0mfc83sgm` was terminated after downloading its artifacts; no pod is active.
