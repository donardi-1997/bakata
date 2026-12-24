# Matriz E2E host-pull: ROLLBACK y escenarios negativos

Prueba: `scripts/test_bci_host_pull_e2e_rollback.py` (offline, sin AWS, SSM,
Docker ni red). Complementa la E2E del camino feliz; este archivo no duplica
la matriz de contrato compartido.

## Cómo se ejecuta

```bash
# Windows (PowerShell)
$env:PYTHONDONTWRITEBYTECODE='1'
python -m unittest discover -s scripts -p "test_bci_host_pull_e2e_rollback.py" -v

# Linux / WSL (las escenas POSIX de rollback sí corren)
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts \
  -p "test_bci_host_pull_e2e_rollback.py" -v
```

## Estados

- **CONTRATO**: corre hoy contra módulos reales de esta base.
- **POSIX**: corre en Linux/WSL; en Windows se salta porque el cambio atómico
  de puntero requiere symlinks reales.
- **GATE**: se salta con `unittest.SkipTest` hasta que la rama de integración
  exista; el sondeo la activa sola.

## Matriz

| Escenario | Prueba | Estado |
| --- | --- | --- |
| Sin cliente SSM en ningún módulo del canal pull (AST) | `HostPullNoSsmTests.test_pull_path_modules_never_build_an_ssm_client` | CONTRATO |
| Ciclo observe sin SSM y recibo sin campos SSM | `HostPullNoSsmTests.test_observe_cycle_never_touches_ssm_and_receipt_has_no_ssm_fields` | CONTRATO |
| `release.install` declarado se rechaza cerrado antes de claim/recibo | `HostPullNoSsmTests.test_declared_install_is_refused_closed_until_integrated` | CONTRATO |
| Epoch viejo / host extranjero rechazado | `IdentityTests.test_old_epoch_and_foreign_host_are_rejected` | CONTRATO |
| Replay no es «estrictamente más nuevo» | `IdentityTests.test_replay_is_not_strictly_newer` | CONTRATO |
| Entrega replicada: cuarentena, sin segunda ejecución | `IdentityTests.test_replayed_delivery_is_quarantined_without_second_execution` | CONTRATO |
| Owner distinto rechazado por autenticación de Control | `IdentityTests.test_owner_is_authenticated_control_side` | CONTRATO |
| Segundo claim pierde CAS sin reintento | `ClaimCasTests.test_second_claim_loses_cas_without_retry` | CONTRATO |
| ACK perdido del claim no otorga autoridad | `ClaimCasTests.test_lost_claim_ack_never_grants_authority` | CONTRATO |
| Publicación de recibo ambigua: reconciliar, no republicar | `ReceiptTests.test_ambiguous_publish_requires_reconciliation_and_is_not_retried` | CONTRATO |
| Recibo ilegible es pendiente, no ausencia | `ReceiptTests.test_unreadable_receipt_is_pending_not_absent` | CONTRATO |
| Recibo completo inválido conserva versión y digest | `ReceiptTests.test_complete_but_invalid_receipt_carries_version_and_digest` | CONTRATO |
| Recibo de otra entrega nunca cierra esta | `ReceiptTests.test_receipt_of_another_delivery_never_matches` | CONTRATO |
| Recibo failed/blocked nunca declara autorización | `ReceiptTests.test_failed_or_blocked_receipt_never_claims_authorization` | CONTRATO |
| ACK perdido del recibo: reinicio reconcilia sin re-ejecutar | `ReceiptTests.test_ambiguous_runtime_reconciles_without_re_execution` | CONTRATO |
| Latch ocupado: segundo request `target-held`, sin sobrescribir | `LatchBarrierTests.test_a_second_request_is_target_held_and_a_replay_is_refused` | CONTRATO |
| CAS perdido conserva el primer claim | `LatchBarrierTests.test_busy_latch_loses_cas_and_keeps_the_first_claim` | CONTRATO |
| Titular obsoleto no avanza | `LatchBarrierTests.test_stale_holder_cannot_advance` | CONTRATO |
| Sin desbloqueo tras send-intent (ni rollback ni recibo rebobinan) | `LatchBarrierTests.test_no_unlock_after_send_intent` | CONTRATO |
| ACK perdido tras CAS: reconciliar, nunca reenviar | `DispatchLostAckTests.test_lost_ack_reconciles_and_never_resends` | CONTRATO |
| command-id inválido se reconcilia sin reintento | `DispatchLostAckTests.test_invalid_command_id_is_reconciled_not_retried` | CONTRATO |
| Envío verificado registra un solo comando | `DispatchLostAckTests.test_verified_send_records_exactly_one_command` | CONTRATO |
| Envío ambiguo nunca se reporta verificado | `DispatchLostAckTests.test_ambiguous_send_is_never_reported_verified` | CONTRATO |
| Rollback elige el último éxito verificado del mismo target | `LedgerRollbackTests.test_rollback_target_is_the_last_verified_success_of_the_target` | CONTRATO |
| Sin release previa verificada no hay rollback | `LedgerRollbackTests.test_rollback_target_absent_when_only_current_succeeded` | CONTRATO |
| La solicitud de rollback fija un SHA previo válido | `LedgerRollbackTests.test_rollback_request_binds_a_valid_previous_sha` | CONTRATO |
| Un install fallido jamás se proyecta como éxito | `LedgerRollbackTests.test_a_failed_install_can_never_be_projected_as_success` | CONTRATO |
| Journal ambiguo queda latcheado para reconciliación | `ExecutorRecoveryTests.test_ambiguous_journal_is_latched_for_reconciliation` | CONTRATO |
| Recuperación runtime sin adaptador: reconciliación | `ExecutorRecoveryTests.test_runtime_recovery_without_adapter_is_reconciliation_required` | CONTRATO |
| Migración no verificada se latchea, no se promueve | `ExecutorRecoveryTests.test_unverified_migration_is_latched_not_promoted` | CONTRATO |
| Journal terminal no muta nada | `ExecutorRecoveryTests.test_terminal_journals_are_returned_without_mutation` | CONTRATO |
| Sin journal no hay recuperación | `ExecutorRecoveryTests.test_nothing_to_recover_for_missing_journal` | CONTRATO |
| La recuperación de datos nunca autoriza restore automático | `ExecutorRecoveryTests.test_data_recovery_never_authorizes_automatic_restore` | CONTRATO |
| Marcador de instalación activo bloquea antes del switch | `ExecutorGateTests.test_active_installation_marker_blocks_before_any_switch` | CONTRATO |
| Journal bloqueante gana al marcador | `ExecutorGateTests.test_blocking_journal_wins_over_the_marker` | CONTRATO |
| Backup fallido no llega al switch y limpia el marcador | `ExecutorGateTests.test_failed_backup_never_reaches_the_switch_and_clears_the_marker` | CONTRATO |
| Migración no verificada bloquea antes del marcador | `ExecutorGateTests.test_unverified_migration_blocks_before_the_marker` | CONTRATO |
| Backup manipulado o caducado rechazado | `ExecutorGateTests.test_backup_verification_rejects_tampering_and_staleness` | CONTRATO |
| Verificación fallida: rollback a la release previa y verificación restaurada | `InstallRollbackTests.test_failed_verification_rolls_back_and_restores_verification` | POSIX |
| Rollback no verificado: latch durable y siguiente install bloqueado | `InstallRollbackTests.test_unverified_rollback_latches_and_blocks_the_next_install` | POSIX |
| Camino feliz: stage → install → verificación → recibo admitido → Control éxito | `HostPullRollbackE2ETests.test_happy_path_stage_install_verify_receipt_admitted` | GATE |
| Install fallido → rollback a release previa verificada | `HostPullRollbackE2ETests.test_failed_install_rolls_back_to_previous_verified_release` | GATE |
| Verificación fallida → rollback + verificación restaurada | `HostPullRollbackE2ETests.test_failed_verification_rolls_back_and_restores_verification` | GATE |
| Latch liberado solo tras reconciliación y recibo admitido | `HostPullRollbackE2ETests.test_latch_released_only_after_reconciliation_and_admitted_receipt` | GATE |
| ACK perdido tras CAS en host-pull: reconciliar, nunca reejecutar | `HostPullRollbackE2ETests.test_lost_ack_after_cas_reconciles_and_never_reexecutes` | GATE |
| Recibo ambiguo: pendiente, sin reinstalar | `HostPullRollbackE2ETests.test_ambiguous_receipt_stays_pending_without_reinstall` | GATE |
| Replay / epoch viejo / owner distinto rechazados | `HostPullRollbackE2ETests.test_replay_old_epoch_and_other_owner_are_rejected` | GATE |
| La rama host-pull nunca invoca SSM | `HostPullRollbackE2ETests.test_host_pull_branch_never_invokes_ssm` | GATE |
| El catálogo admite install y sigue cerrado | `HostPullRollbackE2ETests.test_catalog_admits_install_and_keeps_the_catalog_closed` | GATE |
| El ejecutor de install se descubre con rollback | `HostPullRollbackE2ETests.test_install_executor_is_discovered_with_rollback` | GATE |

## Sondas de integración

Los GATE buscan capacidades, no un nombre de archivo fijo:

- host: `catalog.operation_supported("release.install")` y una clase en
  `infra/host-agent/` con métodos `install` y `rollback`/`rollback_install`;
- Control: un callable en `infra/ops-control/` cuyo nombre ligue
  `host`+`pull` para el despacho, y otro que además mencione
  `admit`/`receipt`/`reconcile`/`closeout` para la admisión del recibo.

Si la capacidad aparece pero el callable no coincide con el protocolo
mínimo documentado en la prueba, el escenario se salta con
«interfaz no reconocida» en vez de afirmar sobre una suposición.
