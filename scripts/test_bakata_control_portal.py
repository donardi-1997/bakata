import json
import datetime as dt
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from package_bakata_control_portal import ROOT, FILES, build
sys.path.insert(0,str(ROOT/"infra/ops-control"))
import portal
import collect_p0
import collect_p1
import collect_p2
import collect_all

ENV={"PORTAL_ORIGIN":"https://example.execute-api.us-east-1.amazonaws.com","AUTH_ORIGIN":"https://example.auth.us-east-1.amazoncognito.com","ISSUER":"issuer","CLIENT_ID":"client"}
def event(**overrides):
    claims={"cognito:groups":"[bakata-control-readers]","token_use":"access","iss":"issuer","client_id":"client","scope":"openid bakata-control/read","sub":"user"}
    claims.update(overrides)
    return {"routeKey":"GET /api/overview","requestContext":{"authorizer":{"jwt":{"claims":claims}}}}

class PortalTests(unittest.TestCase):
    def test_authorization(self):
        with patch.dict(os.environ,ENV):
            self.assertTrue(portal.authorized(event()))
            for fields in ({"token_use":"id"},{"scope":"openid"},{"cognito:groups":"[other]"},{"client_id":"other"},{"iss":"other"},{"sub":""}):
                e=event(**fields)
                self.assertFalse(portal.authorized(e))
                self.assertEqual(portal.overview(e,None)["statusCode"],403)
            self.assertEqual(portal.overview({},None)["statusCode"],403)
    def test_shell_has_no_inventory(self):
        with patch.dict(os.environ,ENV):
            for route in ("GET /","GET /app.js","GET /config.json"):
                r=portal.shell({"routeKey":route,"requestContext":{"domainName":"example.execute-api.us-east-1.amazonaws.com"}},None)
                self.assertEqual(r["statusCode"],200)
                self.assertEqual(r["headers"]["Cache-Control"],"no-store")
            self.assertEqual(portal.shell({"routeKey":"GET /api/overview"},None)["statusCode"],404)
            self.assertEqual(set(json.loads(portal.shell({"routeKey":"GET /config.json","requestContext":{"domainName":"example.execute-api.us-east-1.amazonaws.com"}},None)["body"])),{"origin","authOrigin","clientId"})
    def test_managed_login_opt_in(self):
        t=json.loads((ROOT/"infra/ops-control/template.json").read_text())
        r=t["Resources"]
        self.assertEqual(t["Parameters"]["EnableManagedLogin"]["Default"],"false")
        self.assertEqual(t["Conditions"]["UseManagedLogin"],{"Fn::Equals":[{"Ref":"EnableManagedLogin"},"true"]})
        self.assertEqual(r["Domain"]["Properties"]["ManagedLoginVersion"],{"Fn::If":["UseManagedLogin",2,1]})
        style=r["ManagedLoginStyle"]
        self.assertEqual(style["Condition"],"UseManagedLogin")
        self.assertEqual(style["Properties"]["ClientId"],{"Ref":"Client"})
        self.assertEqual(style["Properties"]["UserPoolId"],{"Ref":"Users"})
        self.assertEqual(style["DependsOn"],"Domain")
        self.assertEqual(r["ShellFunction"]["Properties"]["Environment"]["Variables"]["MANAGED_LOGIN_LANGUAGE"],{"Fn::If":["UseManagedLogin","es",""]})
        event={"routeKey":"GET /config.json","requestContext":{"domainName":"example.execute-api.us-east-1.amazonaws.com"}}
        for language in ("","es","unexpected"):
            with patch.dict(os.environ,dict(ENV,MANAGED_LOGIN_LANGUAGE=language)):
                config=json.loads(portal.shell(event,None)["body"])
                self.assertEqual(config.get("loginLanguage"),"es" if language=="es" else None)
        self.assertEqual(r["Users"]["Properties"]["MfaConfiguration"],"ON")
        self.assertTrue(r["Users"]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])

    def test_config_origin_allowlist(self):
        legacy="example.execute-api.us-east-1.amazonaws.com"
        custom="control.bakata.store"
        def config(domain, headers=None):
            return portal.shell({"routeKey":"GET /config.json","requestContext":{"domainName":domain},
                                 "headers":headers or {}},None)
        with patch.dict(os.environ,dict(ENV,CUSTOM_PORTAL_ORIGIN="https://"+custom)):
            for domain in (legacy,custom):
                r=config(domain,{"host":"evil.invalid","x-forwarded-host":"evil.invalid"})
                self.assertEqual(r["statusCode"],200)
                self.assertEqual(json.loads(r["body"])["origin"],"https://"+domain)
            for domain in (None,"evil.invalid",custom+".evil.invalid",custom+":443","https://"+custom):
                self.assertEqual(config(domain,{"host":custom})["statusCode"],403)
            self.assertEqual(portal.shell({"routeKey":"GET /config.json"},None)["statusCode"],403)
        with patch.dict(os.environ,dict(ENV,CUSTOM_PORTAL_ORIGIN="")):
            self.assertEqual(config(custom)["statusCode"],403)
            self.assertEqual(config(legacy)["statusCode"],200)

    def test_custom_domain_template_contract(self):
        t=json.loads((ROOT/"infra/ops-control/template.json").read_text())
        r=t["Resources"]
        self.assertEqual(t["Parameters"]["CustomDomainCertificateArn"]["Default"],"")
        self.assertEqual(t["Conditions"]["UseCustomDomain"],{"Fn::Not":[{"Fn::Equals":[{"Ref":"CustomDomainCertificateArn"},""]}]})
        domain=r["PortalCustomDomain"]
        self.assertEqual(domain["Type"],"AWS::ApiGatewayV2::DomainName")
        self.assertEqual(domain["Condition"],"UseCustomDomain")
        self.assertEqual(domain["Properties"]["DomainName"],"control.bakata.store")
        self.assertEqual(domain["Properties"]["DomainNameConfigurations"],[{
            "CertificateArn":{"Ref":"CustomDomainCertificateArn"},"EndpointType":"REGIONAL","SecurityPolicy":"TLS_1_2"}])
        mapping=r["PortalCustomDomainMapping"]
        self.assertEqual(mapping["Type"],"AWS::ApiGatewayV2::ApiMapping")
        self.assertEqual(mapping["Condition"],"UseCustomDomain")
        self.assertEqual(mapping["Properties"],{"ApiId":{"Ref":"HttpApi"},"DomainName":{"Ref":"PortalCustomDomain"},"Stage":{"Ref":"Stage"}})
        for key in ("CallbackURLs","LogoutURLs"):
            self.assertEqual(r["Client"]["Properties"][key],[{"Fn::Sub":"${HttpApi.ApiEndpoint}/"},
                {"Fn::If":["UseCustomDomain","https://control.bakata.store/",{"Ref":"AWS::NoValue"}]}])
        self.assertEqual(r["ShellFunction"]["Properties"]["Environment"]["Variables"]["CUSTOM_PORTAL_ORIGIN"],
                         {"Fn::If":["UseCustomDomain","https://control.bakata.store",""]})
        self.assertEqual(t["Outputs"]["CustomPortalDnsTarget"]["Value"],{"Fn::GetAtt":["PortalCustomDomain","RegionalDomainName"]})
        self.assertNotIn("DisableExecuteApiEndpoint",r["HttpApi"]["Properties"])

    def test_inventory_redacts_raw_and_unknown(self):
        client=Mock()
        row={"name":"bakata-prod-4gb","tags":[{"key":"Project","value":"Bakata"},{"key":"Environment","value":"production"}],
             "location":{"regionName":"us-east-1"},"state":{"name":"running"},"isStaticIp":True,"publicIpAddress":"203.0.113.1","arn":"private-arn"}
        client.get_instances.return_value={"instances":[row]}
        client.get_static_ips.return_value={"staticIps":[{"name":"bakata-dev-ip","isAttached":True,"attachedTo":"bakata-prod-4gb","ipAddress":"203.0.113.1"}]}
        client.get_instance_snapshots.return_value={"instanceSnapshots":[{"fromInstanceName":"bakata-prod-4gb","state":"available","name":"private-snapshot"}]}
        result=portal.collect(client)
        self.assertEqual(result["environments"][0]["network"],"verified")
        self.assertEqual(result["environments"][0]["snapshots"],1)
        self.assertIsNone(result["environments"][1]["actual"])
        self.assertFalse(result["deploy_enabled"])
        for sensitive in ("203.0.113.1","private-arn","private-snapshot"):
            self.assertNotIn(sensitive,json.dumps(result))
        client.get_instances.return_value={"instances":[row,row]}
        self.assertIsNone(portal.collect(client)["environments"][0]["actual"])
    def _release_ops_client(self, objects):
        class Body:
            def __init__(self, raw):
                self.raw = raw
            def read(self, size=-1):
                return self.raw if size is None or size < 0 else self.raw[:size]
            def close(self):
                pass
        def get_object(**kwargs):
            key = kwargs["Key"]
            if key not in objects:
                raise RuntimeError("NoSuchKey")
            raw, version = objects[key]
            if isinstance(raw, (dict, list)):
                raw = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
            elif isinstance(raw, str):
                raw = raw.encode()
            return {"Body": Body(raw), "ContentLength": len(raw), "VersionId": version}
        client = Mock()
        client.get_object.side_effect = get_object
        return client

    def test_release_operations_live_shaped_and_ledger_absent(self):
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        sha = "a" * 40
        cid = portal.release_center.correlation_id(sha, "production", 5, 2, 9)
        command = "4db9d2b9-1234-4567-89ab-1234567890ab"
        operator_sub = "12345678-1234-4567-89ab-1234567890ab"
        latch = {"schema": "bakata-control-prod-dispatch-latch-v1",
                 "target": "production", "correlation_id": cid,
                 "request_sha256": "b" * 64, "generation": 1, "nonce": "d" * 64,
                 "run_id": 49559556497, "run_attempt": 1, "phase": "command-recorded",
                 "command_id": command, "updated_at": "2026-12-15T11:00:00+00:00",
                 "execution_authorized": False}
        claim = dict(latch, phase="reserved", command_id=None,
                     updated_at="2026-12-15T10:00:00+00:00")
        checks = {name: "pass" for name in ("runtime_inventory", "wordpress",
                  "woocommerce", "mariadb", "bakata_core", "proxy", "security")}
        receipt = {"schema": "bakata-control-prod-receipt-v1", "sha": sha,
                   "correlation_id": cid, "target": "production", "ci_run": 5,
                   "ci_attempt": 2, "artifact_id": 9,
                   "github_digest": "sha256:" + "e" * 64,
                   "runtime_digest": "9" * 64, "run_id": 49559556497,
                   "run_attempt": 1, "command_id": command,
                   "managed_node": "mi-00a0a0f9c8820db5c",
                   "document": "Bakata-Prod-Deploy", "document_version": "2",
                   "state": "succeeded", "observed_at": "2026-12-15T11:30:00+00:00",
                   "backup_receipt_sha256": "9" * 64,
                   "restore_receipt_sha256": "9" * 64,
                   "previous_runtime_digest": "9" * 64,
                   "observed_runtime_digest": "9" * 64, "checks": checks,
                   "commercial_recovery_verified": False}
        request = {"schema": "bakata-control-request-reservation-v1", "sha": sha,
                   "target": "production", "ci_run": 5, "ci_attempt": 2,
                   "publisher_run": 7, "publisher_attempt": 2, "artifact_id": 9,
                   "github_digest": "sha256:" + "e" * 64, "correlation_id": cid,
                   "operator_sub": operator_sub, "created": "2026-12-15T09:00:00+00:00",
                   "state": "blocked", "reason": "execution-not-enabled",
                   "deployment_authorized": False, "deployment_performed": False}
        closeout = {"schema": "bakata-control-dispatch-closeout-v1",
                    "correlation_id": cid, "generation": 1,
                    "command_id": command,
                    "receipt_version": "receiptVersionZZrnpwxYST",
                    "receipt_sha256": "8" * 64, "admission_sha256": "7" * 64,
                    "outcome": "succeeded-verified",
                    "closed_at": "2026-12-15T11:45:00+00:00",
                    "execution_authorized": False}
        # ledger.jsonl intentionally absent: its 404 must degrade gracefully.
        objects = {
            portal.RELEASE_LATCH_KEY: (latch, "latchVersion0001"),
            portal.RELEASE_HISTORY_PREFIX + cid + ".json": (
                {"schema": "bakata-control-dispatch-admission-v1", "claim": claim,
                 "request_version": "requestVersion77"}, "historyVersion77"),
            portal.RELEASE_REQUEST_PREFIX + cid + ".json": (request, "requestVersion01"),
            portal.RELEASE_RECEIPT_PREFIX + cid + ".json": (receipt, "receiptVersionZZrnpwxYST"),
            portal.RELEASE_CLOSEOUT_PREFIX + cid + ".json": (closeout, "closeoutVersionZZyYZ2lnCa"),
        }
        with patch.dict(os.environ, {"AWS_ACCOUNT_ID": "765761474007"}):
            ops = portal.release_operations_evidence(
                self._release_ops_client(objects), "bucket", now)
        self.assertEqual(ops["state"], "observed")
        self.assertEqual(ops["dispatch"]["generation"], 1)
        self.assertEqual(ops["dispatch"]["run_id"], 49559556497)
        self.assertEqual(ops["dispatch"]["command_id"], command)
        self.assertEqual(ops["history"]["state"], "admitted")
        self.assertEqual(ops["request"]["sha"], sha)
        self.assertEqual(ops["receipt"]["sha"], sha)
        self.assertEqual(ops["receipt"]["version_suffix"], "rnpwxYST")
        self.assertEqual(ops["receipt"]["checks_passed"], 7)
        self.assertEqual(ops["closeout"]["outcome"], "succeeded-verified")
        self.assertEqual(ops["closeout"]["version_suffix"], "yYZ2lnCa")
        self.assertEqual(ops["closeout"]["receipt_version_suffix"], "rnpwxYST")
        self.assertEqual(ops["ledger"],
                         {"state": "unavailable", "entries": 0, "latest": [],
                          "rollback_target": None, "previous_verified": None})
        dumped = json.dumps(ops)
        for private in ("d" * 64, "9" * 64, operator_sub):
            self.assertNotIn(private, dumped)
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        self.assertIn('succeeded:"CI exitoso"', app)
        self.assertIn('opsBox.id="release-operations"', app)
        self.assertIn("Disponible", app)

    def test_release_operations_ledger_present_without_latch(self):
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        def entry(state, created):
            return {"schema": "bakata-control-release-ledger-entry-v1",
                    "correlation_id": "c" * 64, "sha": "a" * 40,
                    "target": "production", "state": state, "verified": False,
                    "created": created, "run_id": 49559556497, "run_attempt": 1}
        ledger_text = chr(10).join([
            json.dumps(entry("requested", "2026-12-15T10:00:00+00:00")),
            json.dumps(entry("dispatched", "2026-12-15T11:00:00+00:00")), ""])
        objects = {portal.RELEASE_LEDGER_KEY: (ledger_text, "ledgerVersion1")}
        with patch.dict(os.environ, {"AWS_ACCOUNT_ID": "765761474007"}):
            ops = portal.release_operations_evidence(
                self._release_ops_client(objects), "bucket", now)
        self.assertEqual(ops["state"], "unknown")
        self.assertIsNone(ops["dispatch"])
        self.assertIsNone(ops["receipt"])
        self.assertIsNone(ops["closeout"])
        self.assertEqual(ops["ledger"]["state"], "observed")
        self.assertEqual(ops["ledger"]["entries"], 2)
        self.assertEqual([row["state"] for row in ops["ledger"]["latest"]],
                         ["dispatched", "requested"])
        self.assertIsNone(ops["ledger"]["rollback_target"])
        self.assertIsNone(ops["ledger"]["previous_verified"])

    def test_release_operations_ledger_rollback_over_all_rows(self):
        # Rollback is computed over ALL rows, not the latest window: two
        # verified successes followed by 23 failures push both verified rows
        # out of the latest-20 window, yet previous/rollback must resolve.
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        def verified(sha, cid):
            return {"schema": "bakata-control-release-ledger-entry-v1",
                    "correlation_id": cid, "sha": sha, "target": "production",
                    "state": "succeeded", "verified": True,
                    "created": "2026-12-15T10:00:00+00:00", "run_id": 42, "run_attempt": 1}
        def failed(cid):
            return {"schema": "bakata-control-release-ledger-entry-v1",
                    "correlation_id": cid, "sha": "d" * 40, "target": "production",
                    "state": "failed", "verified": False,
                    "created": "2026-12-15T11:00:00+00:00"}
        rows = [verified("b" * 40, "1" * 64), verified("c" * 40, "2" * 64)]
        rows[1]["rollback_of"] = "b" * 40
        rows += [failed("%064x" % i) for i in range(3, 26)]
        ledger_text = chr(10).join(json.dumps(row) for row in rows) + chr(10)
        objects = {portal.RELEASE_LEDGER_KEY: (ledger_text, "ledgerVersion1")}
        with patch.dict(os.environ, {"AWS_ACCOUNT_ID": "765761474007"}):
            # Installed is the newest verified success: rollback is the older one.
            ops = portal.release_operations_evidence(
                self._release_ops_client(objects), "bucket", now,
                installed_sha="c" * 40)
            self.assertEqual(ops["ledger"]["entries"], 25)
            self.assertEqual(len(ops["ledger"]["latest"]), 20)
            self.assertEqual(ops["ledger"]["previous_verified"], "c" * 40)
            self.assertEqual(ops["ledger"]["rollback_target"], "b" * 40)
            # Installed unrelated: both resolve to the newest verified success.
            ops = portal.release_operations_evidence(
                self._release_ops_client(objects), "bucket", now,
                installed_sha="e" * 40)
            self.assertEqual(ops["ledger"]["previous_verified"], "c" * 40)
            self.assertEqual(ops["ledger"]["rollback_target"], "c" * 40)
            # Invalid installed SHA is treated as unknown, never inferred.
            ops = portal.release_operations_evidence(
                self._release_ops_client(objects), "bucket", now,
                installed_sha="not-a-sha")
            self.assertEqual(ops["ledger"]["rollback_target"], "c" * 40)
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        self.assertIn("rollback_of", app)
        self.assertIn("Objetivo de reversión", app)
        self.assertIn("Ver ejecución #", app)

    def test_phase2_app_contract_strings(self):
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        # P1: eligibility copy, prepareFailure codes, strict-Full-CI relabel.
        self.assertIn('"release-pin-changed":', app)
        self.assertIn('"already-deployed":', app)
        self.assertIn('"operator-approval-required":', app)
        self.assertIn("Requiere aprobación del operador; la ejecución permanece bloqueada.", app)
        self.assertIn("Elegibilidad en la revalidación:", app)
        self.assertIn("CI inventario:", app)
        self.assertIn("Full CI estricto: este se verifica solo al pulsar", app)
        # P3: pending section and single main truth.
        self.assertIn("Pendientes de desplegar", app)
        self.assertIn("data.github.main_sha", app)
        self.assertIn("Fuente de main:", app)
        # P4: alerts for latch reconciliation, failed/rolled-back, GitHub unknown.
        self.assertIn('phase==="reconciliation-required"', app)
        self.assertIn('entry.state==="failed"', app)
        self.assertIn('entry.state==="rolled-back"', app)
        self.assertIn('data.github?.state!=="available"', app)
        # P5: CID query input after reload, 64-hex client-side validation.
        self.assertIn('id="release-cid-query"', app)
        self.assertIn("/^[a-f0-9]{64}$/.test(value||\"\")", app)
        self.assertIn('element("button","Consultar"', app)
        # P6: coverage honesty copy retained.
        self.assertIn("no implica ausencia", app)

    def test_cid_invalid_feedback_theme_persistence_and_main_sha_strings(self):
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        # CID: inline feedback only for a non-empty invalid value, cleared
        # when valid/empty; the Consultar gate itself is unchanged.
        self.assertIn('cidError.id="release-cid-error"', app)
        self.assertIn('cidError.setAttribute("aria-live","polite")', app)
        self.assertIn("El identificador debe tener 64 caracteres hexadecimales en minúsculas.", app)
        self.assertIn("cidInput.value.length>0&&!cidValid(cidInput.value)", app)
        self.assertIn('cidError.textContent=invalid?"El identificador debe tener', app)
        self.assertIn('cidError.textContent=invalid?"El identificador debe tener 64 caracteres hexadecimales en minúsculas.":"";', app)
        self.assertIn("cidError.hidden=!invalid;", app)
        self.assertIn("syncCidFeedback();", app)
        self.assertIn("cidLabel,cidInput,cidError,cidButton", app)
        # Main head always comes from the backend field, never this page.
        self.assertIn('"Main según GitHub: "+gh.main_sha.slice(0,12)', app)
        self.assertIn("validSha(data.github.main_sha)?data.github.main_sha:null", app)
        self.assertNotIn("commits[0]", app)
        # Theme: persisted in localStorage, applied on load, never cleared
        # by the session-clear/logout path (sessionStorage STORE only).
        self.assertIn('const THEME_KEY="bakata-control-theme";', app)
        self.assertIn("localStorage.getItem(THEME_KEY)", app)
        self.assertIn("localStorage.setItem(THEME_KEY,value)", app)
        self.assertIn("value===\"dark\"||value===\"light\"", app)
        self.assertIn("applyStoredTheme();", app)
        self.assertLess(app.index("applyStoredTheme();"),
                        app.index('addEventListener("click",toggleTheme)'))
        self.assertNotIn("localStorage.removeItem", app)
        self.assertIn('sessionStorage.removeItem(STORE)', app)

    def test_silent_restore_main_single_truth_and_honest_labels(self):
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        html = (ROOT / "infra/ops-control/index.html").read_text(encoding="utf-8")
        portal_src = (ROOT / "infra/ops-control/portal.py").read_text(encoding="utf-8")
        import bab_aggregate
        # 1: silent reload restore reuses the existing authorize flow. Only a
        # non-credential marker is persisted (sessionStorage, tab-scoped),
        # set after a successful exchange and cleared with the session; the
        # access token itself stays memory-only and no /api/me probe exists
        # (template.json has no such route, so unauthenticated load probes
        # no authenticated endpoint at all).
        self.assertIn('const SESSION_RESTORE="bco-sso-restore-v1";', app)
        self.assertIn('sessionStorage.setItem(SESSION_RESTORE,"1")', app)
        self.assertIn('sessionStorage.removeItem(SESSION_RESTORE)', app)
        self.assertIn('sessionRestoreMarked()', app)
        self.assertIn('if(sessionRestoreMarked()){$("access").hidden=true;status("Restableciendo sesión…");await login();}', app)
        self.assertLess(app.index("access=token.access_token"),
                        app.index('sessionStorage.setItem(SESSION_RESTORE,"1")'))
        self.assertNotIn('setItem(SESSION_RESTORE,access', app)
        self.assertNotIn("/api/me", app)
        template = json.loads((ROOT / "infra/ops-control/template.json").read_text())
        routes = [v["Properties"]["RouteKey"] for v in template["Resources"].values()
                  if v["Type"] == "AWS::ApiGatewayV2::Route"]
        self.assertFalse(any("/api/me" in route for route in routes), routes)
        # 2: infra card shows the installed SHA (existing P0 field) as a short
        # link to the observability anchor; stale/unknown stays honest.
        self.assertIn('link(installedSha.slice(0,12),"#p0")', app)
        self.assertIn("freshEvidence(data.p0,300000)?p0ProdCommit:null", app)
        self.assertIn('"Evidencia vencida"', app)
        self.assertNotIn('"Ver observabilidad"', app)
        # 3: single main truth everywhere repository.main is shown: GitHub
        # main_sha wins, P1 inventory is the labelled fallback.
        github_main = 'data.github?.state==="available"&&validSha(data.github.main_sha)?data.github.main_sha:null'
        self.assertGreaterEqual(app.count(github_main), 2)
        self.assertGreaterEqual(app.count('"inventario P1"'), 2)
        self.assertGreaterEqual(app.count("const main=githubMain||repoMain;"), 2)
        self.assertIn('"Fuente de main: "+mainSource+"."', app)
        # 4a: BAB freshness label derives from the consumer state field only;
        # the documented window matches bab_aggregate.MAX_AGE_SECONDS.
        self.assertIn("function babFreshnessLabel(state)", app)
        self.assertIn('state==="fresh"?"Reciente":state==="stale"?"Vencido"', app)
        self.assertIn("bab_aggregate.aggregate(json.loads(raw),now)", portal_src)
        self.assertIn("ventana de frescura del consumidor: 15 min (900 s)", app)
        self.assertIn("%d s" % bab_aggregate.MAX_AGE_SECONDS, app)
        # 4b: registered count is labelled against total rows; sessions state
        # their denominator; unknown is never presented as inactive.
        self.assertIn('"Registrados: "+registeredShown+" de "+totalRows+" filas; las sesiones se cuentan sobre las "+totalRows+" filas. «Sin verificar» no significa inactivo."', app)
        self.assertIn('"Distinto de registrado · sobre "+totalRows+" filas"', app)
        self.assertIn('"Presencia declarada · "+registeredShown+" de "+totalRows+" filas"', app)
        # 5: backup labels distinguish collector output absent from a receipt
        # that does not accredit a fact; verified copy is unchanged and no
        # label claims verification without the parser fields.
        self.assertIn("Sin recibo válido en el respaldo", app)
        self.assertIn("sin salida del colector", app)
        self.assertIn("el recibo del respaldo no acredita integridad", app)
        self.assertIn("Sin commit fuente en el recibo", app)
        self.assertIn("function backupSourceCommitLabel(b)", app)
        self.assertIn("El último intento y la última copia completa son el mismo grupo", app)
        self.assertIn('"verification":verification', portal_src)
        # 6: copy matches collector cadences (fast 2 min / slow 30 min), the
        # 60 s poll only re-consults; no client-side caching of the overview.
        self.assertIn("la evidencia de host se publica cada ~2 minutos", html)
        self.assertIn("el inventario P1 cada ~30 minutos", html)
        self.assertNotIn("Actualización automática cada minuto mientras", html)
        self.assertIn('cache:"no-store"', app)
        # 7: CID input is described by its inline error and flagged invalid.
        self.assertIn('cidInput.setAttribute("aria-describedby","release-cid-error")', app)
        self.assertIn('cidInput.setAttribute("aria-invalid",String(invalid))', app)
        # 8: card/metric text wraps by word/hyphen instead of mid-word breaks.
        self.assertIn(".metric strong,.card p,.card dd{overflow-wrap:break-word;hyphens:auto}", html)
        # 9: pagination buttons show the in-flight consultation on the spot.
        self.assertIn('more.textContent="Consultando inventario…"', app)
        self.assertIn('back.textContent="Consultando inventario…"', app)

    def test_three_clocks_backup_gate_and_bab_ttl(self):
        # Three clocks kept apart in app.js: portal consultation (client-side
        # last successful /api/overview), collector capture (payload captured
        # per section) and backup age vs 24 h gated by the P1 collector (1 h).
        # No portal.py field was missing: p1.captured, backup.latest_complete
        # and agents.captured already ride in the payload, so only app.js grows.
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        self.assertIn("overviewLoadedAt=Date.now()", app)
        self.assertIn("evidence=data;overviewLoadedAt=Date.now();render(data);", app)
        self.assertIn("function portalQueryLabel()", app)
        self.assertIn('"Consulta del portal: "+portalQueryLabel()', app)
        self.assertIn('Captura del inventario: "+localDate(data.captured)', app)
        self.assertIn('"Consulta del portal "+portalQueryLabel()', app)
        self.assertIn("function backupFreshnessLabel(b,envelopeStale)", app)
        self.assertIn('if(envelopeStale)return "captura del colector vencida";', app)
        self.assertIn("function backupAgeExpired(b)", app)
        self.assertIn('age>86400000;}', app)
        self.assertIn('if(backupAgeExpired(b))return "Vencido";', app)
        self.assertIn('b&&backupAgeExpired(b)?"Vencido"', app)
        self.assertIn('["Frescura",backupFreshnessLabel(b,envelopeStale)]', app)
        self.assertIn("captura del colector vencida (última captura P1 obsoleta)", app)
        self.assertIn('"Captura vencida"', app)
        self.assertIn("antigüedad \"+backupAgeLabel(b.latest_complete)", app)
        # BAB consumer TTL stays 900 s end to end (backend state, untouched).
        import bab_aggregate
        self.assertEqual(bab_aggregate.MAX_AGE_SECONDS, 900)
        self.assertIn("ventana de frescura del consumidor: 15 min (900 s)", app)
        # Backend envelopes behind the fixtures: P1 fresh + backup 16 h is a
        # fresh backup; P1 captured 2 h ago is a stale envelope whose backup
        # is still fresh, which is exactly why the JS gate exists. A BAB
        # aggregate older than 900 s classifies stale, never fresh.
        now = dt.datetime(2026, 12, 7, 14, 40, tzinfo=dt.timezone.utc)
        def p1(captured, complete_age_hours):
            return portal.p1_evidence({
                "schema": "bakata-control-p1-v1", "captured": captured.isoformat(),
                "costs": None, "release": {"decision": "blocked"}, "repository": None,
                "backup": {"state": "inventory-complete", "count": 2,
                           "latest": (captured - dt.timedelta(hours=1)).isoformat(),
                           "latest_attempt": (captured - dt.timedelta(hours=1)).isoformat(),
                           "latest_complete": (captured - dt.timedelta(hours=complete_age_hours)).isoformat(),
                           "files": 4, "bytes": 100, "expected": 4,
                           "source": {"bucket": "example-bucket", "prefix": "prod4gb/"}}}, now)
        fresh = p1(now, 16)
        self.assertEqual(fresh["state"], "fresh")
        self.assertEqual(fresh["backup"]["freshness"], "fresh")
        stale_p1 = p1(now - dt.timedelta(hours=2), 1)
        self.assertEqual(stale_p1["state"], "stale")
        self.assertEqual(stale_p1["backup"]["freshness"], "fresh")
        doc = {"schema": "bakata-bab-aggregate-v1",
               "generated_at": int(now.timestamp()) - 901, "source_digest": "a" * 64,
               "agents": [{"id": "A1", "registered": True, "active_session": True,
                           "responsibility": "Control", "goal": "g", "task": "t",
                           "blockers": 0, "pending_messages": 0, "checkpoint": "cp",
                           "last_activity": "2026-12-07T10:00:00Z"}],
               "counts": {"registered": 1, "active": 1, "blockers": 0, "pending_messages": 0}}
        self.assertEqual(bab_aggregate.aggregate(doc, now)["state"], "stale")
        self.assertEqual(bab_aggregate.aggregate(
            dict(doc, generated_at=int(now.timestamp()) - 900), now)["state"], "fresh")

    def test_phase4_app_contract_strings(self):
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        self.assertIn("Sesión sin verificar", app)
        self.assertIn('+" confirmadas · "+unknownSessions+" sin verificar"', app)
        self.assertIn("Captura BAB vencida hace ", app)
        self.assertIn("última actividad hace ", app)
        self.assertIn("Sin copias encontradas", app)
        self.assertIn('"sin publicar"', app)
        self.assertIn("obsoleta · capturada hace ", app)
        self.assertIn("Contenedor proxy", app)
        self.assertIn("Hostname del host", app)
        self.assertIn("Nodo administrado", app)
        self.assertIn("item.host_observed_at", app)
        self.assertIn("Último intento", app)
        self.assertIn("Última copia completa", app)
        self.assertIn('every(k=>Number.isSafeInteger(x.counts?.[k]))', app)
        self.assertIn('rows.length?success+" / "+rows.length:"Sin verificar"', app)
        self.assertIn("const p0Fresh=freshEvidence(data.p0,300000);", app)
        self.assertIn("const prodInstalled=p0Fresh&&validSha", app)
        self.assertIn('freshEvidence(data.p0,300000)&&data.p0?.production?.commit_basis==="mounted-pointer"', app)
        self.assertNotIn("mounted-checkout", app)

    def test_phase3_app_deep_link_backup_labels_and_linkage_copy(self):
        app = (ROOT / "infra/ops-control/app.js").read_text(encoding="utf-8")
        # P8: copyable ops-deploy deep-link prefilled only from pinned refs.
        self.assertIn("gh workflow run ops-deploy.yml --repo donardi-1997/bakata --ref main -f source=", app)
        self.assertIn('id="execute-production"', app)
        self.assertIn("Ejecución manual en GitHub (copiar comando)", app)
        self.assertIn("aprobación del entorno production", app)
        self.assertIn("doble opt-in (dispatch=true y BCO_DISPATCH_ENABLED=true)", app)
        self.assertIn("Control no ejecuta nada", app)
        self.assertIn("omite deliberadamente la frase de autorización y owner_sub", app)
        self.assertNotIn("-f authorization=", app)
        self.assertNotIn("-f owner_sub=", app)
        self.assertNotIn("-f dispatch=", app)
        self.assertNotIn("/api/releases/execute", app)
        self.assertNotIn("/api/releases/approve", app)
        self.assertNotIn("/api/releases/reconcile", app)
        # P7: backup verification labels from portal fields only.
        self.assertIn("backupIntegrityLabel", app)
        self.assertIn("backupRestoreLabel", app)
        self.assertIn("backupAvailabilityLabel", app)
        self.assertIn("Verificada (recibo remoto)", app)
        self.assertIn("Verificada en ensayo desechable", app)
        self.assertIn("Commit fuente del respaldo", app)
        self.assertIn("validSha(b?.source_commit)", app)
        self.assertIn("backupSourceCommitLabel(b)", app)
        self.assertIn("Disponibilidad del recibo", app)
        # P9: CID/correlation recomputed from identical pins; latch anchor.
        self.assertIn("se recalculan desde idénticas referencias fijadas (misma fórmula)", app)
        self.assertIn("run_id del latch de despacho es el ancla de la ejecución", app)
        self.assertIn("misma fórmula que el CID de la solicitud", app)
        self.assertIn("run_id del latch enlazado es el ancla de la ejecución", app)
        # No new execution routes and no SSM execution from the collector.
        template = json.loads((ROOT / "infra/ops-control/template.json").read_text())
        routes = [v["Properties"]["RouteKey"] for v in template["Resources"].values()
                  if v["Type"] == "AWS::ApiGatewayV2::Route"]
        for banned in ("execute", "approve", "reconcile"):
            self.assertFalse(any(banned in route for route in routes), routes)
        collector = (ROOT / "infra/ops-control/cloud_collector.py").read_text(encoding="utf-8")
        self.assertNotIn('client("ssm")', collector)
        self.assertNotIn("send_command", collector.lower())

    def test_read_envelopes_missing_vs_unknown_and_agents_sessions(self):
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        with patch.dict(os.environ, {"AWS_ACCOUNT_ID": "765761474007"}):
            empty = self._release_ops_client({})
            self.assertEqual(portal.read_p0(empty, "bucket", now)["state"], "missing")
            self.assertEqual(portal.read_p1(empty, "bucket", now)["state"], "missing")
            self.assertEqual(portal.read_p2(empty, "bucket", now)["state"], "missing")
            agents_missing = portal.read_agents(empty, "bucket", now)
            self.assertEqual(agents_missing["state"], "missing")
            self.assertEqual(agents_missing["sessions"], {"active": None, "unknown": None})
            broken = self._release_ops_client({
                portal.P0_KEY: ("not-json", "v1"), portal.P1_KEY: ("{}", "v1"),
                portal.P2_KEY: ("{}", "v1"), portal.BAB_KEY: ("not-json", "v1")})
            self.assertEqual(portal.read_p0(broken, "bucket", now)["state"], "unknown")
            self.assertEqual(portal.read_p1(broken, "bucket", now)["state"], "unknown")
            self.assertEqual(portal.read_p2(broken, "bucket", now)["state"], "unknown")
            agents_unknown = portal.read_agents(broken, "bucket", now)
            self.assertEqual(agents_unknown["state"], "unknown")
            self.assertEqual(agents_unknown["sessions"], {"active": None, "unknown": None})
            # A botocore-shaped ClientError with a 404 code is also absent.
            class Absent(Exception):
                response = {"Error": {"Code": "404"},
                            "ResponseMetadata": {"HTTPStatusCode": 404}}
            client = Mock()
            client.get_object.side_effect = Absent()
            self.assertEqual(portal.read_p0(client, "bucket", now)["state"], "missing")
            # Valid BAB aggregate passes sessions through.
            generated = int(now.timestamp()) - 60
            doc = {"schema": "bakata-bab-aggregate-v1", "generated_at": generated,
                   "source_digest": "a" * 64,
                   "agents": [{"id": "A1", "registered": True, "active_session": "unknown",
                               "responsibility": "Control", "goal": "g", "task": "t",
                               "blockers": 1, "pending_messages": 2, "checkpoint": "cp",
                               "last_activity": "2026-12-15T11:00:00Z"}],
                   "counts": {"registered": 1, "active": 0, "blockers": 1, "pending_messages": 2}}
            valid = self._release_ops_client({portal.BAB_KEY: (doc, "v1")})
            view = portal.read_agents(valid, "bucket", now)
            self.assertEqual(view["state"], "fresh")
            self.assertEqual(view["sessions"], {"active": 0, "unknown": 1})
            self.assertEqual(view["counts"]["blockers"], 1)

    def test_p1_backup_missing_and_latest_complete_ages(self):
        now = dt.datetime(2026, 12, 7, 14, 40, tzinfo=dt.timezone.utc)
        base = {"schema": "bakata-control-p1-v1", "captured": now.isoformat(),
                "costs": None, "release": {"decision": "blocked"}, "repository": None}
        missing = dict(base, backup={"state": "missing", "count": 0, "latest": None,
                                     "latest_attempt": None, "latest_complete": None,
                                     "files": 0, "bytes": 0, "expected": 4,
                                     "source": {"bucket": "example-bucket", "prefix": "prod4gb/"}})
        result = portal.p1_evidence(missing, now)
        self.assertEqual(result["backup"]["state"], "missing")
        self.assertEqual(result["backup"]["count"], 0)
        self.assertEqual(result["backup"]["freshness"], "missing")
        self.assertIsNone(result["backup"]["latest_complete"])
        incomplete = dict(base, backup={
            "state": "incomplete", "count": 3,
            "latest": (now - dt.timedelta(hours=1)).isoformat(),
            "latest_attempt": (now - dt.timedelta(hours=1)).isoformat(),
            "latest_complete": (now - dt.timedelta(days=3)).isoformat(),
            "files": 2, "bytes": 100, "expected": 4,
            "source": {"bucket": "example-bucket", "prefix": "prod4gb/"}})
        aged = portal.p1_evidence(incomplete, now)
        self.assertEqual(aged["backup"]["state"], "incomplete")
        self.assertEqual(aged["backup"]["latest_attempt"], incomplete["backup"]["latest_attempt"])
        self.assertEqual(aged["backup"]["latest_complete"], incomplete["backup"]["latest_complete"])
        self.assertEqual(aged["backup"]["freshness"], "stale")
        fresh_complete = dict(base, backup=dict(
            incomplete["backup"], latest_complete=(now - dt.timedelta(hours=2)).isoformat()))
        self.assertEqual(portal.p1_evidence(fresh_complete, now)["backup"]["freshness"], "fresh")
        # DB unhealthy is passed through, not sanitised to unknown.
        p0raw = {"schema": "bakata-control-p0-v1", "captured": now.isoformat(),
                 "production": {"wordpress": "healthy", "database": "unhealthy",
                                "storefront": "healthy", "woo_store_api": "healthy"},
                 "workflows": []}
        self.assertEqual(portal.p0_evidence(p0raw, now)["production"]["database"], "unhealthy")

    def test_decorate_environments_production_only(self):
        now = dt.datetime(2026, 12, 7, 14, 40, tzinfo=dt.timezone.utc)
        raw = {"schema": "bakata-control-p0-v1", "captured": now.isoformat(),
               "production": {"commit": "a" * 40, "pointer": "verified", "mounts": "verified",
                              "release_marker": "clear", "host_captured": now.isoformat(),
                              "hostname": "ip-172-26-7-217", "node_id": "mi-00a0a0f9c8820db5c",
                              "wordpress": "healthy", "database": "healthy",
                              "storefront": "healthy", "woo_store_api": "healthy",
                              "resources": {"captured": now.isoformat(), "cpu_pct": 10}},
               "workflows": []}
        p0 = portal.p0_evidence(raw, now)
        self.assertEqual(p0["state"], "fresh")
        envs = [{"environment": "production", "provisioned": True, "state": "running", "observed_at": now.isoformat()},
                {"environment": "qa", "provisioned": True, "state": "running", "observed_at": now.isoformat()},
                {"environment": "qa", "provisioned": False, "state": "not-provisioned", "observed_at": now.isoformat()}]
        portal.decorate_environments(envs, p0)
        self.assertEqual(envs[0]["availability"], "available")
        self.assertEqual(envs[0]["host_observed_at"], now.isoformat())
        self.assertEqual(envs[0]["hostname"], "ip-172-26-7-217")
        self.assertEqual(envs[0]["node_id"], "mi-00a0a0f9c8820db5c")
        self.assertEqual(envs[1]["availability"], "unknown")
        self.assertNotIn("host_observed_at", envs[1])
        self.assertNotIn("hostname", envs[1])
        self.assertEqual(envs[2]["availability"], "not-provisioned")
        self.assertIsNone(envs[2]["observed_at"])

    def test_resource_evidence_skew_and_fingerprint_observed_at(self):
        now = dt.datetime(2026, 12, 7, 16, 0, tzinfo=dt.timezone.utc)
        ahead = {"captured": (now + dt.timedelta(seconds=20)).isoformat(), "cpu_pct": 10}
        self.assertIsNotNone(portal.resource_evidence(ahead, now, now))
        too_ahead = {"captured": (now + dt.timedelta(seconds=31)).isoformat(), "cpu_pct": 10}
        self.assertIsNone(portal.resource_evidence(too_ahead, now, now))
        one = {"production": {"sha": "a" * 40, "state": "observed", "observed_at": "t1"}}
        two = {"production": {"sha": "a" * 40, "state": "observed", "observed_at": "t2"}}
        self.assertNotEqual(portal._installed_fingerprint(one), portal._installed_fingerprint(two))

    def test_cloud_probe_symmetry_and_backup_groups(self):
        import importlib.util
        import types
        import urllib.error
        boto = types.ModuleType("boto3")
        boto.client = Mock(side_effect=AssertionError("unexpected AWS request"))
        config = types.ModuleType("botocore.config")
        config.Config = Mock()
        with patch.dict(sys.modules, {"boto3": boto, "botocore.config": config}):
            spec = importlib.util.spec_from_file_location(
                "cloud_fixture2", ROOT / "infra/ops-control/cloud_collector.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        class FakeResp:
            def __init__(self, status, body=b"[]"):
                self.status = status; self._body = body
            def read(self, size=-1):
                return self._body if size is None or size < 0 else self._body[:size]
            def __enter__(self): return self
            def __exit__(self, *args): return False
        class FakeOpener:
            def __init__(self, outcome): self.outcome = outcome
            def open(self, req, timeout=None):
                if isinstance(self.outcome, Exception): raise self.outcome
                return self.outcome
        def probe_with(outcome, woo=False):
            with patch.object(module.urllib.request, "build_opener", return_value=FakeOpener(outcome)):
                return module.probe(woo)
        self.assertEqual(probe_with(FakeResp(200, b"[]"), True), "healthy")
        self.assertEqual(probe_with(FakeResp(200, b"{}"), True), "unknown")
        self.assertEqual(probe_with(FakeResp(204)), "healthy")
        self.assertEqual(probe_with(urllib.error.HTTPError("u", 404, "x", {}, None)), "unhealthy")
        self.assertEqual(probe_with(urllib.error.HTTPError("u", 503, "x", {}, None), True), "unhealthy")
        self.assertEqual(probe_with(urllib.error.HTTPError("u", 301, "x", {}, None)), "unknown")
        self.assertEqual(probe_with(urllib.error.URLError("timed out")), "unknown")
        # Backup: latest attempt incomplete, older complete group exists.
        groups = ["prod4gb/backup-20261205T000000Z/", "prod4gb/backup-20261207T000000Z/"]
        def contents(prefixes):
            return [{"Key": prefixes[0]["Prefix"] + name, "Size": 10} for name in
                    ("database.sql.gz", "wordpress.tar.gz", "receipt.json", "SHA256SUMS")]
        s3 = Mock()
        def list_objects(**kwargs):
            prefix = kwargs["Prefix"]
            if prefix == module.BACKUP_PREFIX:
                return {"CommonPrefixes": [{"Prefix": g} for g in groups]}
            if prefix == groups[0]:
                return {"Contents": contents([{"Prefix": prefix}])}
            return {"Contents": [{"Key": prefix + "database.sql.gz", "Size": 10}]}
        s3.list_objects_v2.side_effect = list_objects
        with patch.object(module, "client", return_value=s3):
            result = module.backup()
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["latest_attempt"], "2026-12-07T00:00:00+00:00")
        self.assertEqual(result["latest_complete"], "2026-12-05T00:00:00+00:00")
        self.assertEqual(result["count"], 2)
        s3.list_objects_v2.side_effect = lambda **kw: {"CommonPrefixes": []}
        with patch.object(module, "client", return_value=s3):
            missing = module.backup()
        self.assertEqual(missing["state"], "missing")
        self.assertEqual(missing["count"], 0)
        self.assertIsNone(missing["latest_complete"])
        self.assertIsNone(missing["verification"])
        self.assertEqual(missing["integrity"], "not-verified")

    def test_cloud_backup_verification_bounded_receipts_only(self):
        import backup_receipts as receipts
        import base64
        import hashlib
        import importlib.util
        import io
        import types
        boto = types.ModuleType("boto3")
        boto.client = Mock(side_effect=AssertionError("unexpected AWS request"))
        config = types.ModuleType("botocore.config")
        config.Config = Mock()
        with patch.dict(sys.modules, {"boto3": boto, "botocore.config": config}):
            spec = importlib.util.spec_from_file_location(
                "cloud_fixture3", ROOT / "infra/ops-control/cloud_collector.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        now = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)
        complete = "prod4gb/backup-20261205T000000Z/"
        attempt = "prod4gb/backup-20261207T000000Z/"
        remote = {"backup": "backup-20261205T000000Z", "candidate": "bakata-prod-4gb",
                  "objects": {name: {"bytes": 100, "sha256": "a" * 64, "version": "v1"}
                              for name in receipts.REQUIRED_OBJECTS},
                  "restore_verified": True, "runtime_digest": "b" * 64,
                  "schema": "bakata-remote-backup-v1", "source_commit": "c" * 40}
        drill = {"candidate": "bakata-prod-4gb", "deployment_authorized": False,
                 "network": "none", "production_activated": False,
                 "restored_file_count": 10100, "restored_table_count": 72,
                 "schema": "bakata-candidate-backup-restore-v1",
                 "status": "verified-disposable-restore"}
        def response(doc):
            raw = json.dumps(doc).encode()
            return {"Body": io.BytesIO(raw), "ContentLength": len(raw),
                    "ChecksumSHA256": base64.b64encode(hashlib.sha256(raw).digest()).decode()}
        docs = {complete + "receipt.json": remote,
                complete + "restore-drill-receipt.json": drill}
        requested = []
        s3 = Mock()
        def list_objects(**kwargs):
            prefix = kwargs["Prefix"]
            if prefix == module.BACKUP_PREFIX:
                return {"CommonPrefixes": [{"Prefix": complete}, {"Prefix": attempt}]}
            if prefix == complete:
                return {"Contents": [{"Key": complete + name, "Size": 10} for name in
                                      ("database.sql.gz", "wordpress.tar.gz", "receipt.json", "SHA256SUMS")]}
            return {"Contents": [{"Key": prefix + "database.sql.gz", "Size": 10}]}
        def get_object(**kwargs):
            requested.append(kwargs["Key"])
            if kwargs["Key"] not in docs:
                raise RuntimeError("denied-or-absent")
            return response(docs[kwargs["Key"]])
        s3.list_objects_v2.side_effect = list_objects
        s3.get_object.side_effect = get_object
        with patch.object(module, "client", return_value=s3):
            result = module.backup(now)
        # Inventory is unchanged; verification adds sanitized parser enums only.
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["latest_complete"], "2026-12-05T00:00:00+00:00")
        self.assertEqual(result["verification"]["availability"], "listed")
        self.assertEqual(result["verification"]["integrity"], "verified")
        self.assertEqual(result["verification"]["freshness"], "fresh")
        self.assertEqual(result["verification"]["restore"], "verified-disposable")
        self.assertEqual(result["verification"]["source_commit"], "c" * 40)
        self.assertEqual(result["integrity"], "verified")
        self.assertEqual(result["restore"], "verified-disposable")
        # Latest attempt differs and its receipts are denied: unknown, fail-closed.
        self.assertEqual(result["latest_attempt_verification"]["availability"], "unknown")
        self.assertEqual(result["latest_attempt_verification"]["integrity"], "unknown")
        self.assertEqual(result["latest_attempt_verification"]["restore"], "unknown")
        # Only the two bounded receipts per distinct group were read.
        self.assertEqual(set(requested), {complete + "receipt.json",
                                          complete + "restore-drill-receipt.json",
                                          attempt + "receipt.json",
                                          attempt + "restore-drill-receipt.json"})
        self.assertFalse(any("database.sql.gz" in key or "wordpress.tar.gz" in key for key in requested))
        # Digests/content from receipts never leave the collector.
        dumped = json.dumps(result)
        self.assertNotIn("a" * 64, dumped)
        self.assertNotIn("b" * 64, dumped)
        self.assertNotIn("objects", dumped)
        # Fallback (packaged Lambda: canonical module unavailable) is identical.
        with patch.dict(sys.modules, {"backup_receipts": None}):
            with patch.object(module, "client", return_value=s3):
                fallback = module.backup_verification(s3, complete, now)
        self.assertEqual(fallback, result["verification"])
        self.assertEqual(fallback, receipts.combine(receipts.remote_receipt(remote, now),
                                                    receipts.restore_receipt(drill)))
        # Oversize and checksum-mismatch objects degrade to unknown, inventory intact.
        big = Mock()
        big.get_object.return_value = {"Body": io.BytesIO(b"x" * 10), "ContentLength": 20000,
                                        "ChecksumSHA256": "bogus"}
        self.assertEqual(module.backup_verification(big, complete, now)["availability"], "unknown")
        tampered = Mock()
        raw = json.dumps(remote).encode()
        tampered.get_object.return_value = {"Body": io.BytesIO(raw), "ContentLength": len(raw),
                                            "ChecksumSHA256": base64.b64encode(b"0" * 32).decode()}
        self.assertEqual(module.backup_verification(tampered, complete, now)["integrity"], "unknown")
        # Collector DX: a failed bounded read logs the exception class only
        # (diagnosable), never the exception message or any payload, and the
        # result still fails closed to unknown.
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            denied = module.backup_verification(s3, attempt, now)
        self.assertEqual(denied["availability"], "unknown")
        self.assertEqual(denied["integrity"], "unknown")
        logged = out.getvalue()
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("denied-or-absent", logged)
        # The slow collector may list the backup bucket and read only the
        # bounded prod4gb receipt objects (never backup payloads); the
        # portal DataRole receipt grant covers only the rehearsals bucket/prefix.
        collectors = json.loads((ROOT / "infra/ops-control/collectors-template.json").read_text())
        slow = collectors["Resources"]["SlowRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        receipts = [st for st in slow if st.get("Sid") == "BackupReceiptsProd4gbReadOnly"]
        self.assertEqual(receipts, [{"Sid": "BackupReceiptsProd4gbReadOnly", "Effect": "Allow",
                                     "Action": ["s3:GetObject"],
                                     "Resource": ["arn:aws:s3:::bakata-dev-backups-765761474007-us-east-1/prod4gb/backup-*/receipt.json",
                                                  "arn:aws:s3:::bakata-dev-backups-765761474007-us-east-1/prod4gb/backup-*/restore-drill-receipt.json"],
                                     "Condition": {"StringEquals": {"s3:ResourceAccount": "765761474007"}}}])
        self.assertFalse(any("s3:GetObject" in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
                             and "bakata-dev-backups" in str(st["Resource"])
                             and "receipt.json" not in str(st["Resource"]) for st in slow))
        self.assertTrue(any("s3:ListBucket" in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
                            and "bakata-dev-backups" in str(st["Resource"]) for st in slow))

    def test_publish_bab_monotonic_guard(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import base64
        import hashlib
        import publish_bab_aggregate as pub
        now = 1_800_000_000
        def doc(generated):
            return {"schema": "bakata-bab-aggregate-v1", "generated_at": generated,
                    "source_digest": "a" * 64,
                    "agents": [{"id": "A1", "registered": True, "active_session": True,
                                "responsibility": "Control", "goal": "g", "task": "t",
                                "blockers": 0, "pending_messages": 1, "checkpoint": "cp",
                                "last_activity": "2026-12-10T10:00:00Z"}],
                    "counts": {"registered": 1, "active": 1, "blockers": 0, "pending_messages": 1}}
        raw = pub.render(doc(now - 60), now)
        checksum = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        def make_read(existing_raw):
            calls = []
            def read(*cmd):
                calls.append(cmd)
                sub = cmd[1]
                if sub == "get-bucket-versioning": return {"Status": "Enabled"}
                if sub == "get-public-access-block":
                    return {"PublicAccessBlockConfiguration": {k: True for k in (
                        "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")}}
                if sub == "list-objects-v2":
                    return {"Contents": [{"Key": pub.KEY, "ETag": "etag1"}]} if existing_raw is not None else {"Contents": []}
                if sub == "get-object":
                    self.assertNotIn("--outfile", cmd)
                    Path(cmd[-1]).write_bytes(existing_raw)
                    return {}
                if sub == "put-object": return {"VersionId": "v-new"}
                if sub == "head-object": return {"VersionId": "v-new", "ChecksumSHA256": checksum}
                raise AssertionError(cmd)
            return read, calls
        # Regression: existing object is newer -> blocked, no put.
        read, calls = make_read(pub.render(doc(now), now))
        with self.assertRaises(ValueError):
            pub.publish(read, raw)
        self.assertFalse(any(c[1] == "put-object" for c in calls))
        self.assertTrue(any(c[1] == "get-object" for c in calls))
        # Ambiguous existing object -> blocked, no put.
        read, calls = make_read(b"not-json")
        with self.assertRaises(ValueError):
            pub.publish(read, raw)
        self.assertFalse(any(c[1] == "put-object" for c in calls))
        # Existing object older -> publish proceeds.
        read, calls = make_read(pub.render(doc(now - 3600), now - 3600))
        self.assertEqual(pub.publish(read, raw), "v-new")
        self.assertTrue(any(c[1] == "put-object" for c in calls))

    def test_repository_evidence_store_artifacts_cap_ten(self):
        now = dt.datetime(2026, 12, 7, 16, 0, tzinfo=dt.timezone.utc)
        def store_row(run_id):
            return {"sha": "a" * 40, "builder_sha": "b" * 40, "run_id": run_id,
                    "attempt": 1, "publisher_state": "unknown",
                    "artifact_state": "unknown"}
        repo = {"captured": now.isoformat(),
                "store_artifacts": [store_row(i) for i in range(1, 11)]}
        result = portal.repository_evidence(repo, now, now)
        self.assertEqual(len(result["store_artifacts"]), 10)
        repo["store_artifacts"].append(store_row(11))
        self.assertIsNone(portal.repository_evidence(repo, now, now)["store_artifacts"])

    def test_release_center_cache_refreshes_when_installed_changes(self):
        calls = []
        def fetch(path, method="GET", body=None):
            calls.append(path)
            if path.startswith("commits?"):
                return [{"sha": "a" * 40,
                         "commit": {"message": "feat: x",
                                    "author": {"name": "Owner", "date": "2026-12-09T00:00:00Z"}},
                         "author": {"login": "donardi-1997"}}]
            if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
                return {"workflow_runs": []}
            if path.startswith("deployments?"):
                return []
            if path.startswith("compare/"):
                return {"status": "ahead", "ahead_by": 2, "behind_by": 0}
            raise AssertionError(path)
        def installed(sha):
            return {"production": {"target": "production", "sha": sha,
                                   "state": "observed", "source": "host-evidence",
                                   "observed_at": "2026-12-15T00:00:00+00:00"},
                    "qa": {"target": "qa", "sha": None, "state": "not-provisioned",
                           "source": None, "observed_at": "2026-12-15T00:00:00+00:00"}}
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "release-center.json"
            first = portal.release_center_evidence(
                fetch=fetch, now=now, page=1, cache_path=cache, installed=installed("b" * 40))
            self.assertEqual(first["installed"]["production"]["sha"], "b" * 40)
            count = len(calls)
            again = portal.release_center_evidence(
                fetch=fetch, now=now + dt.timedelta(minutes=5), page=1,
                cache_path=cache, installed=installed("b" * 40))
            self.assertEqual(again, first)
            self.assertEqual(len(calls), count)
            refreshed = portal.release_center_evidence(
                fetch=fetch, now=now + dt.timedelta(minutes=6), page=1,
                cache_path=cache, installed=installed("c" * 40))
            self.assertEqual(refreshed["installed"]["production"]["sha"], "c" * 40)
            self.assertGreater(len(calls), count)

    def test_release_center_cache_reuses_page1_head_for_later_pages(self):
        calls = []
        def fetch(path, method="GET", body=None):
            calls.append(path)
            if path == "commits?sha=main&per_page=30&page=1":
                return [{"sha": "a" * 40, "commit": {"message": "feat: head", "author": {"name": "Owner", "date": "2026-12-09T00:00:00Z"}}, "author": {"login": "donardi-1997"}}]
            if path == "commits?sha=main&per_page=30&page=2":
                return [{"sha": "b" * 40, "commit": {"message": "feat: older", "author": {"name": "Owner", "date": "2026-12-08T00:00:00Z"}}, "author": {"login": "donardi-1997"}}]
            if path == "commits?sha=main&per_page=1&page=1":
                return [{"sha": "a" * 40, "commit": {"message": "feat: head", "author": {"name": "Owner", "date": "2026-12-09T00:00:00Z"}}, "author": {"login": "donardi-1997"}}]
            if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
                return {"workflow_runs": []}
            if path.startswith("deployments?"):
                return []
            raise AssertionError(path)
        now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "release-center.json"
            first = portal.release_center_evidence(
                fetch=fetch, now=now, page=1, cache_path=cache)
            self.assertEqual(first["main_sha"], "a" * 40)
            calls.clear()
            second = portal.release_center_evidence(
                fetch=fetch, now=now + dt.timedelta(minutes=5), page=2,
                cache_path=cache)
            self.assertEqual(second["commits"][0]["sha"], "b" * 40)
            # main_sha is the cached page-1 head, not this page's first row,
            # and reusing it costs no extra head lookup on GitHub.
            self.assertEqual(second["main_sha"], "a" * 40)
            self.assertNotIn("commits?sha=main&per_page=1&page=1", calls)
            self.assertIn("commits?sha=main&per_page=30&page=2", calls)
        # Without the cache, page 2 still resolves the head with one
        # bounded page-1 lookup instead of mislabeling its first row.
        calls.clear()
        uncached = portal.release_center_evidence(
            fetch=fetch, now=now, page=2, cache=False)
        self.assertEqual(uncached["main_sha"], "a" * 40)
        self.assertEqual(uncached["commits"][0]["sha"], "b" * 40)
        self.assertIn("commits?sha=main&per_page=1&page=1", calls)

    def test_release_center_evidence_cached_and_bounded(self):
        calls=[]
        def fetch(path, method="GET", body=None):
            calls.append(path)
            if path.startswith("commits?"):
                return [{"sha":"a"*40,"commit":{"message":"feat: x","author":{"name":"Owner","date":"2026-12-09T00:00:00Z"}},"author":{"login":"donardi-1997"}}]
            if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
                return {"workflow_runs":[]}
            if path.startswith("deployments?"):
                return []
            raise AssertionError(path)
        now=dt.datetime(2026,12,9,12,0,tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            cache=Path(folder)/"release-center.json"
            first=portal.release_center_evidence(fetch=fetch,now=now,page=1,cache_path=cache)
            self.assertEqual(first["state"],"available")
            self.assertFalse(first["deploy_enabled"])
            self.assertEqual(first["commits"][0]["ci"]["state"],"none")
            self.assertFalse(first["commits"][0]["full_ci_verified"])
            count=len(calls)
            again=portal.release_center_evidence(fetch=fetch,now=now+dt.timedelta(minutes=5),page=1,cache_path=cache)
            self.assertEqual(again,first)
            self.assertEqual(len(calls),count)
            portal.release_center_evidence(fetch=fetch,now=now+dt.timedelta(minutes=11),page=1,cache_path=cache)
            self.assertGreater(len(calls),count)
            cache.write_text('{"fetched":0,"pages":{"1":{"sha":"'+"b"*40+'"}}}')
            fresh=portal.release_center_evidence(fetch=fetch,now=now+dt.timedelta(minutes=30),page=1,cache_path=cache)
            self.assertEqual(fresh["commits"][0]["sha"],"a"*40)
        with self.assertRaises(ValueError):
            portal.release_center_evidence(fetch=fetch,page=0,cache=False)
        with self.assertRaises(ValueError):
            portal.release_center_evidence(fetch=fetch,page=21,cache=False)

    def test_github_fetch_rejects_foreign_paths(self):
        for bad in ("https://evil.example/x","../secret","a\nb","","repos/x"):
            with self.assertRaises(ValueError):
                portal.github_fetch(bad)

    def test_exact_ci_source_read_paths_are_authenticated_and_read_only(self):
        sha = "a" * 40
        allowed = [f"contents/.github/workflows/ci.yml?ref={sha}",
                   f"contents/docs/ci/required-step-manifest.json?ref={sha}"]
        with patch("urllib.request.urlopen") as opener:
            for path in allowed:
                with self.assertRaisesRegex(ValueError, "github-source-auth-required"):
                    portal.github_fetch(path)
                with self.assertRaises(ValueError):
                    portal.github_fetch(path, method="POST", authorization="fixture-token")
                with self.assertRaises(ValueError):
                    portal.github_fetch(path, body={}, authorization="fixture-token")
            for path in ("contents/.github/workflows/ci.yml?ref=main",
                         f"contents/scripts/bci_gate.py?ref={sha}",
                         allowed[0] + "&extra=true",
                         f"contents/.github/workflows/ci.yml?ref={'a'*39}"):
                with self.assertRaises(ValueError):
                    portal.github_fetch(path, authorization="fixture-token")
            opener.assert_not_called()
            response = Mock()
            response.__enter__ = Mock(return_value=Mock(read=Mock(return_value=b"{}")))
            response.__exit__ = Mock(return_value=False)
            opener.return_value = response
            for path in allowed:
                self.assertEqual(portal.github_fetch(path, authorization="fixture-token"), {})
                request = opener.call_args.args[0]
                self.assertEqual(request.full_url,
                                 "https://api.github.com/repos/donardi-1997/bakata/" + path)
                self.assertEqual(request.get_method(), "GET")
        self.assertEqual(FILES["bci_topology.py"], "scripts/bci_topology.py")

    def test_exact_main_compare_transport_is_authenticated_and_read_only(self):
        sha = "a" * 40
        path = f"compare/{sha}...main"
        with patch("urllib.request.urlopen") as opener:
            for bad in ("compare/../main", f"compare/{sha}..main",
                        f"compare/{sha}...other", path + "?extra=true",
                        path + "/../secret", "actions/../secret",
                        f"compare/{sha[:-1]}...main", f"compare/{sha.upper()}...main"):
                with self.assertRaises(ValueError):
                    portal.github_fetch(bad, authorization="fixture-token")
            for options in ({}, {"method":"POST","authorization":"fixture-token"},
                            {"body":{},"authorization":"fixture-token"}):
                with self.assertRaises(ValueError):
                    portal.github_fetch(path, **options)
            opener.assert_not_called()
            response = Mock()
            response.__enter__ = Mock(return_value=Mock(read=Mock(return_value=b'{"status":"identical"}')))
            response.__exit__ = Mock(return_value=False)
            opener.return_value = response
            self.assertEqual(portal.github_fetch(path, authorization="fixture-token"),{"status":"identical"})
            req=opener.call_args.args[0]
            self.assertEqual(req.full_url,"https://api.github.com/repos/donardi-1997/bakata/"+path)
            self.assertEqual(req.get_method(),"GET")
            self.assertEqual(req.get_header("Authorization"),"Bearer fixture-token")

    def test_pagination_bounded(self):
        client=Mock()
        client.get_instances.return_value={"instances":[],"nextPageToken":"repeat"}
        with self.assertRaises(ValueError):
            portal.pages(client,"get_instances","instances")
    def test_p0_evidence_and_freshness(self):
        now=dt.datetime(2026,12,7,14,40,tzinfo=dt.timezone.utc)
        evidence={"schema":"bakata-control-p0-v1","captured":now.isoformat(),
                  "production":{"commit":"a"*40,"tracked":"clean","pointer":"verified","mounts":"verified","release_marker":"clear",
                                "host_captured":(now-dt.timedelta(seconds=60)).isoformat(),
                                "containers":{"wordpress":{"name":"bakata-cutover-wp","status":"running"},
                                              "mariadb":{"name":"x"*33,"status":"running"},
                                              "proxy":{"name":"bakata-proxy","status":"bogus"}},
                                "hostname":"ip-172-26-7-217","node_id":"mi-00a0a0f9c8820db5c",
                                "wordpress":"healthy","database":"healthy","storefront":"healthy","woo_store_api":"unknown",
                                "private":"do-not-expose"},
                  "workflows":[{"workflow":"foundation","run_id":42,"head_sha":"b"*40,"status":"completed","conclusion":"success","url":"evil"}]}
        result=portal.p0_evidence(evidence,now)
        self.assertEqual(result["state"],"fresh")
        self.assertEqual(result["production"]["commit"],"a"*40)
        self.assertEqual(result["production"]["commit_basis"],"mounted-pointer")
        self.assertEqual(result["production"]["observed_at"],(now-dt.timedelta(seconds=60)).isoformat())
        self.assertEqual(result["production"]["hostname"],"ip-172-26-7-217")
        self.assertEqual(result["production"]["node_id"],"mi-00a0a0f9c8820db5c")
        self.assertEqual(result["production"]["containers"]["wordpress"],{"name":"bakata-cutover-wp","status":"running"})
        self.assertEqual(result["production"]["containers"]["mariadb"],{"name":None,"status":"running"})
        self.assertEqual(result["production"]["containers"]["proxy"],{"name":"bakata-proxy","status":"unknown"})
        self.assertNotIn("do-not-expose",json.dumps(result))
        self.assertNotIn("evil",json.dumps(result))
        self.assertEqual(portal.p0_evidence(evidence,now+dt.timedelta(minutes=6))["state"],"stale")
        self.assertEqual(portal.p0_evidence(evidence,now-dt.timedelta(minutes=1))["state"],"unknown")
        pointer=dict(evidence, production=dict(evidence["production"], tracked="unknown", pointer="verified"))
        pointed=portal.p0_evidence(pointer,now)
        self.assertEqual(pointed["production"]["commit"],"a"*40)
        self.assertEqual(pointed["production"]["commit_basis"],"mounted-pointer")
        for change in ({"mounts":"unknown"},{"release_marker":"present"},{"pointer":"unknown"}):
            self.assertIsNone(portal.p0_evidence(
                dict(pointer, production=dict(pointer["production"], **change)), now)["production"]["commit"])
        environments=[{"environment":"production","provisioned":True,"observed_at":now.isoformat()},
                      {"environment":"qa","provisioned":False,"observed_at":now.isoformat()}]
        installed=portal.installed_release(pointed,environments)
        self.assertEqual(installed["production"]["sha"],"a"*40)
        self.assertEqual(installed["production"]["state"],"observed")
        self.assertEqual(installed["qa"]["state"],"not-provisioned")
        stale=portal.installed_release(portal.p0_evidence(evidence,now+dt.timedelta(minutes=6)),environments)
        self.assertEqual(stale["production"]["state"],"stale")
        unknown=portal.installed_release(portal.p0_evidence(
            dict(evidence, production=dict(evidence["production"], commit=None)),now),environments)
        self.assertEqual(unknown["production"]["state"],"unknown")
        # tracked=clean alone is no longer a commit basis (dead path).
        dirty_tracked=dict(evidence, production=dict(evidence["production"], tracked="dirty", pointer="verified"))
        self.assertEqual(portal.p0_evidence(dirty_tracked,now)["production"]["commit"],"a"*40)
        tracked_only=dict(evidence, production=dict(evidence["production"], tracked="clean", pointer="unknown"))
        self.assertIsNone(portal.p0_evidence(tracked_only,now)["production"]["commit"])
        self.assertEqual(portal.p0_evidence(tracked_only,now)["production"]["commit_basis"],"unknown")
        evidence["workflows"][0]["workflow"]="arbitrary"
        degraded=portal.p0_evidence(evidence,now)
        self.assertEqual(degraded["state"],"fresh")
        self.assertEqual(degraded["workflows"],[])
        self.assertEqual(degraded["production"]["commit"],"a"*40)
        self.assertEqual(portal.p0_evidence(None,now)["state"],"unknown")

    def test_devops_history_and_repository_evidence(self):
        now=dt.datetime(2026,12,7,16,0,tzinfo=dt.timezone.utc)
        row={"workflow":"foundation","run_id":42,"head_sha":"a"*40,"status":"completed",
             "conclusion":"success","run_started_at":(now-dt.timedelta(minutes=2)).isoformat(),
             "updated_at":now.isoformat(),"run_attempt":1,"private":"never-show"}
        history=portal.workflow_history([row],"foundation",now)
        self.assertEqual(history[0]["run_attempt"],1)
        self.assertNotIn("private",history[0])
        self.assertEqual(portal.workflow_history([row,row],"foundation",now),[])
        self.assertEqual(portal.workflow_history([row],"portal",now),[])
        self.assertEqual(portal.workflow_history([row]*6,"foundation",now),[])
        repo={"captured":now.isoformat(),"main":{"sha":"b"*40},
              "pulls":[{"number":254,"draft":True,"base":"main","updated_at":now.isoformat(),"url":"never-show"}],
              "release":{"id":1,"tag":"v3.0.0","published_at":now.isoformat()}}
        result=portal.repository_evidence(repo,now,now)
        self.assertEqual(result["pulls"][0]["number"],254)
        self.assertEqual(result["main"]["sha"],"b"*40)
        self.assertEqual(result["release"]["tag"],"v3.0.0")
        repo["census_artifact"]={"run_id":42,"attempt":1,"sha":"a"*40,"ci_state":"success","artifact_state":"listed","artifact_id":17,"deployment_authorized":True,"url":"never-show"}
        census=portal.repository_evidence(repo,now,now)["census_artifact"]
        self.assertEqual(census["scope"],"inventory-only")
        self.assertNotIn("deployment_authorized",census)
        self.assertNotIn("url",census)
        repo["census_artifact"]["ci_state"]="failure"
        self.assertIsNone(portal.repository_evidence(repo,now,now)["census_artifact"])
        self.assertNotIn("never-show",json.dumps(result))
        self.assertIsNone(portal.repository_evidence(repo,now,now+dt.timedelta(hours=2)))
        repo["pulls"].append(repo["pulls"][0])
        self.assertIsNone(portal.repository_evidence(repo,now,now)["pulls"])
        repo["release"]["tag"]="<script>"
        self.assertIsNone(portal.repository_evidence(repo,now,now)["release"])

    def test_resource_evidence_optional_bounded_and_source_aged(self):
        now=dt.datetime(2026,12,7,16,0,tzinfo=dt.timezone.utc)
        sample={"captured":now.isoformat(),"cpu_pct":0,"memory_pct":52,
                "root_disk_pct":100,"uptime_seconds":86401,"private":"omit"}
        result=portal.resource_evidence(sample,now,now)
        self.assertEqual(result,{"captured":now.isoformat(),"cpu_pct":0,"memory_pct":52,
                                 "root_disk_pct":100,"uptime_seconds":86401})
        self.assertIsNone(portal.resource_evidence(sample,now+dt.timedelta(seconds=181),now))
        self.assertIsNone(portal.resource_evidence(sample,now,now+dt.timedelta(seconds=301)))
        self.assertIsNone(portal.resource_evidence(None,now,now))
        sample.update(cpu_pct=True,memory_pct=-1,root_disk_pct=101,uptime_seconds=1.5)
        self.assertIsNone(portal.resource_evidence(sample,now,now))
        sample.update(cpu_pct=45)
        self.assertEqual(portal.resource_evidence(sample,now,now),
                         {"captured":now.isoformat(),"cpu_pct":45})

    def test_catalog_evidence_and_host_read_only_query(self):
        import importlib.util
        import types
        boto=types.ModuleType("boto3")
        config=types.ModuleType("botocore.config")
        config.Config=Mock()
        with patch.dict(sys.modules,{"boto3":boto,"botocore.config":config}):
            spec=importlib.util.spec_from_file_location("host_fixture",ROOT/"infra/ops-control/host_observer.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        now=dt.datetime(2026,12,7,16,0,tzinfo=dt.timezone.utc)
        sample=module.parse_catalog("12\t24\t2026-12-07T15:00:00.000Z\n",now)
        self.assertEqual(sample["products"],12)
        self.assertEqual(sample["observations"],24)
        self.assertEqual(module.parse_catalog("0\t0\tNULL\n",now)["products"],0)
        self.assertIn("START TRANSACTION READ ONLY",module.CATALOG_COMMAND)
        self.assertIn("max_statement_time=1",module.CATALOG_COMMAND)
        self.assertIn("wp_bakata_visible_catalog",module.CATALOG_COMMAND)
        for raw in ("2\t1\t2026-12-07T15:00:00Z","0\t1\t2026-12-07T15:00:00Z",
                    "1\t1\tNULL","0\t0\t2026-12-07T15:00:00Z","1\t1\t2026-12-07T17:00:00Z"):
            with self.assertRaises(ValueError):
                module.parse_catalog(raw,now)
        host={"tracked":"clean","mounts":"verified","release_marker":"clear","wordpress":"healthy","database":"healthy"}
        with patch.object(module.subprocess,"run") as run:
            for blocked in ({"mounts":"unknown"},{"wordpress":"unknown"},{"database":"unknown"},{"release_marker":"present"}):
                self.assertIsNone(module.catalog_metrics(dict(host,**blocked),"true"))
            run.assert_not_called()
            run.side_effect=module.subprocess.TimeoutExpired("catalog",5)
            self.assertIsNone(module.catalog_metrics(host,"true"))
            self.assertEqual(run.call_args.kwargs["timeout"],5)
        raw_host=("commit="+"a"*40+"\npointer=verified\ntracked=dirty_or_unknown\n"
                  "wp=healthy\ndb=unhealthy\nmounts=verified\nrelease_marker=clear\n"
                  "container_wordpress_name=bakata-cutover-wp\ncontainer_wordpress_status=running\n"
                  "container_mariadb_name=bakata-cutover-db\ncontainer_mariadb_status=exited\n"
                  "container_proxy_name=unknown\ncontainer_proxy_status=unknown\n")
        parsed=module.parse_host(raw_host)
        self.assertEqual((parsed["commit"],parsed["pointer"]),("a"*40,"verified"))
        self.assertEqual(parsed["database"],"unhealthy")
        self.assertEqual(parsed["containers"]["wordpress"],{"name":"bakata-cutover-wp","status":"running"})
        self.assertEqual(parsed["containers"]["mariadb"],{"name":"bakata-cutover-db","status":"exited"})
        self.assertEqual(parsed["containers"]["proxy"],{"name":None,"status":"unknown"})
        self.assertIn('ping_exit=',module.HOST_COMMAND)
        self.assertIn("db=unhealthy",module.HOST_COMMAND)
        self.assertIn("4*|5*) echo wp=unhealthy",module.HOST_COMMAND)
        self.assertNotIn("2*|3*|4*) echo wp=healthy",module.HOST_COMMAND)
        for broken in (raw_host.replace("pointer=verified\n",""),
                       raw_host+"pointer=verified\n",
                       raw_host.replace("pointer=verified","pointer=other")):
            with self.assertRaises(ValueError):
                module.parse_host(broken)
        sts=Mock()
        sts.get_caller_identity.return_value={"Arn":"arn:aws:sts::765761474007:assumed-role/BakataProdSSMRole/mi-00a0a0f9c8820db5c"}
        self.assertEqual(module.caller_identity(sts)[1],"mi-00a0a0f9c8820db5c")
        for arn in ("arn:aws:iam::765761474007:role/BakataProdSSMRole",
                    "arn:aws:sts::765761474007:assumed-role/Other/mi-00a0a0f9c8820db5c",
                    "arn:aws:sts::765761474007:assumed-role/BakataProdSSMRole/ip-172-26-7-217"):
            sts.get_caller_identity.return_value={"Arn":arn}
            with self.assertRaises(ValueError):
                module.caller_identity(sts)
        with patch.object(module.socket,"gethostname",return_value="ip-172-26-7-217.ec2.internal"):
            self.assertEqual(module.local_hostname(),"ip-172-26-7-217")
        with patch.object(module.socket,"gethostname",return_value="not-a-host"):
            with self.assertRaises(ValueError):
                module.local_hostname()
        sample["secret"]="never-show"
        result=portal.catalog_evidence(sample,now,now)
        self.assertEqual(result["products"],12)
        self.assertNotIn("secret",result)
        self.assertIsNone(portal.catalog_evidence(dict(sample,products=True),now,now))
        self.assertIsNone(portal.catalog_evidence(dict(sample,mode="synthetic"),now,now))
        self.assertIsNone(portal.catalog_evidence(sample,now+dt.timedelta(seconds=181),now))
        self.assertIsNone(portal.catalog_evidence(sample,now,now+dt.timedelta(seconds=301)))
        self.assertIsNone(portal.catalog_evidence(dict(sample,latest_observation=None),now,now))
        raw={"schema":"bakata-control-p0-v1","captured":now.isoformat(),"production":dict(host,commit="a"*40,pointer="verified",catalog=sample),"workflows":[]}
        self.assertEqual(portal.p0_evidence(raw,now)["production"]["catalog"],result)
        raw["production"]["pointer"]="unknown"
        self.assertIsNone(portal.p0_evidence(raw,now)["production"]["catalog"])
        self.assertEqual(portal.p0_evidence(raw,now)["state"],"fresh")

    def test_p0_host_parser_and_iam(self):
        text="commit="+"a"*40+"\ntracked=clean\nwp=healthy\ndb=healthy\nmounts=verified\nrelease_marker=clear\n"
        self.assertEqual(collect_p0.parse_host(text)["wordpress"],"healthy")
        unknown=collect_p0.parse_host(text.replace("commit="+"a"*40,"commit=unknown"))
        self.assertIsNone(unknown["commit"])
        with self.assertRaises(ValueError):
            collect_p0.parse_host(text.replace("commit="+"a"*40,"commit=short"))
        with self.assertRaises(ValueError):
            collect_p0.parse_host(text+"secret=bad")
        r=json.loads((ROOT/"infra/ops-control/template.json").read_text())["Resources"]
        statements=r["DataRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        s3=[s for s in statements if "s3:GetObject" in s["Action"] and isinstance(s["Resource"],dict)]
        self.assertEqual(s3,[{"Effect":"Allow","Action":["s3:GetObject"],
             "Resource":{"Fn::Sub":"arn:${AWS::Partition}:s3:::${PackageBucket}/observability/"+key+"/current.json"},
             "Condition":{"StringEquals":{"s3:ResourceAccount":{"Ref":"AWS::AccountId"}}}} for key in ("p0","p1","p2")])
        self.assertEqual(r["DataFunction"]["Properties"]["Environment"]["Variables"]["P0_BUCKET"],{"Ref":"PackageBucket"})
        self.assertNotIn("P0_BUCKET",r["ShellFunction"]["Properties"]["Environment"]["Variables"])

    def test_p1_evidence_never_authorizes_deploy_or_restore(self):
        now=dt.datetime(2026,12,7,14,40,tzinfo=dt.timezone.utc)
        raw={"schema":"bakata-control-p1-v1","captured":now.isoformat(),
             "backup":{"state":"inventory-complete","count":2,"latest":now.isoformat(),"files":4,"expected":4,"bytes":100,
                       "integrity":"verified","restore":"verified","secret":"never-show"},
             "costs":{"scope":"account","metric":"UnblendedCost","start":"2026-12-01","end_exclusive":"2026-12-07",
                      "estimated":True,"usd_micros":2000000,"services":[{"service":"lightsail","usd_micros":2000000}]},
             "release":{"decision":"approved","commit":"a"*40}}
        result=portal.p1_evidence(raw,now)
        self.assertEqual(result["state"],"fresh")
        self.assertEqual(result["release"]["decision"],"blocked")
        self.assertEqual(result["backup"]["restore"],"not-verified")
        self.assertEqual(result["backup"]["integrity"],"not-verified")
        self.assertNotIn("never-show",json.dumps(result))
        old=dict(raw, backup=dict(raw["backup"], latest=(now-dt.timedelta(days=3)).isoformat(),
                                  source={"bucket":"example-bucket","prefix":"prod4gb/"}))
        aged=portal.p1_evidence(old,now)
        self.assertEqual(aged["state"],"fresh")  # evidence age, not backup age
        self.assertEqual(aged["backup"]["freshness"],"stale")
        self.assertEqual(aged["backup"]["source"]["bucket"],"example-bucket")
        boundary=dict(raw, backup=dict(raw["backup"], latest=(now-dt.timedelta(days=1)).isoformat()))
        self.assertEqual(portal.p1_evidence(boundary,now)["backup"]["freshness"],"fresh")
        boundary["backup"]["latest"]=(now-dt.timedelta(days=1,seconds=1)).isoformat()
        self.assertEqual(portal.p1_evidence(boundary,now)["backup"]["freshness"],"stale")
        for broken in ({"expected":0},{"expected":7},{"expected":"4"},{"expected":True},
                       {"files":5},{"bytes":0},{"latest":(now+dt.timedelta(minutes=1)).isoformat()}):
            self.assertIsNone(portal.p1_evidence(dict(raw, backup=dict(raw["backup"], **broken)),now)["backup"])
        missing=dict(raw, backup=dict(raw["backup"]))
        missing["backup"].pop("expected")
        self.assertIsNone(portal.p1_evidence(missing,now)["backup"])
        wrong_contract=dict(raw, backup=dict(raw["backup"], expected=5, files=5,
                                             source={"bucket":"example-bucket","prefix":"prod4gb/"}))
        self.assertIsNone(portal.p1_evidence(wrong_contract,now)["backup"])
        self.assertEqual(result["costs"]["usd_micros"],2000000)
        raw["costs"]["billing_captured"]=now.isoformat()
        raw["costs"]["daily"]=[{"date":"2026-12-%02d"%i,"usd_micros":2000000 if i==1 else 0,"estimated":True} for i in range(1,7)]
        self.assertEqual(len(portal.p1_evidence(raw,now)["costs"]["daily"]),6)
        raw["costs"]["daily"][0]["usd_micros"]=1
        self.assertNotIn("daily",portal.p1_evidence(raw,now)["costs"])
        raw["costs"]["billing_captured"]=(now-dt.timedelta(hours=31)).isoformat()
        self.assertIsNone(portal.p1_evidence(raw,now)["costs"])
        raw["costs"]["billing_captured"]=now.isoformat()
        raw["costs"]["usd_micros"]=1
        self.assertIsNone(portal.p1_evidence(raw,now)["costs"])
        self.assertEqual(portal.p1_evidence(raw,now+dt.timedelta(hours=2))["state"],"stale")
        self.assertEqual(collect_p1.gate(None)["decision"],"blocked")

    def test_p1_backup_verification_passthrough_and_not_verified_fallback(self):
        now=dt.datetime(2026,12,7,14,40,tzinfo=dt.timezone.utc)
        complete=(now-dt.timedelta(hours=2)).isoformat()
        attempt=(now-dt.timedelta(hours=1)).isoformat()
        verification={"availability":"listed","integrity":"verified","freshness":"fresh",
                      "restore":"verified-disposable","captured":complete,
                      "source_commit":"c"*40,"restore_tables":72,"restore_files":10100}
        attempt_verification={"availability":"listed","integrity":"unknown","freshness":"fresh",
                               "restore":"unknown","captured":attempt,
                               "source_commit":"d"*40,"restore_tables":None,"restore_files":None}
        def raw_with(backup_overrides):
            backup={"state":"incomplete","count":3,"latest":attempt,"latest_attempt":attempt,
                    "latest_complete":complete,"files":2,"bytes":100,"expected":4,
                    "source":{"bucket":"example-bucket","prefix":"prod4gb/"}}
            backup.update(backup_overrides)
            return {"schema":"bakata-control-p1-v1","captured":now.isoformat(),
                    "backup":backup,"costs":None,"release":{"decision":"blocked"},"repository":None}
        # Parser output for the complete copy replaces not-verified defaults;
        # a differing latest attempt is surfaced separately, never merged.
        result=portal.p1_evidence(raw_with({"verification":verification,
                                             "latest_attempt_verification":attempt_verification}),now)
        backup=result["backup"]
        self.assertEqual((backup["integrity"],backup["restore"],backup["availability"]),
                         ("verified","verified-disposable","listed"))
        self.assertEqual(backup["source_commit"],"c"*40)
        self.assertEqual(backup["freshness"],"fresh")
        self.assertEqual(backup["verification"],verification)
        self.assertEqual(backup["latest_attempt_verification"],attempt_verification)
        self.assertNotIn("a"*64,json.dumps(backup))
        # Absent parser output stays not-verified; top-level spoofed strings
        # (integrity/restore) are never trusted without the nested object.
        spoofed=portal.p1_evidence(raw_with({"integrity":"verified","restore":"verified"}),now)["backup"]
        self.assertEqual((spoofed["integrity"],spoofed["restore"],spoofed["availability"]),
                         ("not-verified","not-verified","not-verified"))
        self.assertIsNone(spoofed["source_commit"])
        self.assertIsNone(spoofed["verification"])
        self.assertEqual(spoofed["freshness"],"fresh")  # inventory-derived, complete copy
        # Parser-unknown output surfaces as unknown, not as verified.
        unknown={"availability":"unknown","integrity":"unknown","freshness":"unknown",
                 "restore":"unknown","captured":None,"source_commit":None,
                 "restore_tables":None,"restore_files":None}
        parsed=portal.p1_evidence(raw_with({"verification":unknown}),now)["backup"]
        self.assertEqual((parsed["availability"],parsed["integrity"],parsed["restore"],parsed["freshness"]),
                         ("unknown","unknown","unknown","unknown"))
        # Incoherent or spoofed verification is rejected whole (fail-closed).
        for broken in (dict(verification,captured=attempt),
                       dict(verification,integrity="verified",availability="unknown",captured=None,source_commit=None),
                       dict(verification,freshness="unknown"),
                       dict(verification,restore_tables=None,restore_files=None),
                       dict(verification,source_commit="not-a-sha"),
                       dict(verification,availability="verified"),
                       dict(verification,secret="never-show")):
            rejected=portal.p1_evidence(raw_with({"verification":broken}),now)["backup"]
            self.assertEqual((rejected["integrity"],rejected["restore"],rejected["availability"]),
                             ("not-verified","not-verified","not-verified"),broken)
            self.assertIsNone(rejected["verification"])
            self.assertNotIn("never-show",json.dumps(rejected))
        # Attempt verification is ignored when the attempt IS the complete copy.
        same=portal.p1_evidence(raw_with({"verification":verification,"latest":complete,
                                           "latest_attempt":complete,
                                           "latest_attempt_verification":attempt_verification}),now)["backup"]
        self.assertIsNone(same["latest_attempt_verification"])
        # Missing-inventory shape carries the not-verified defaults too.
        missing=portal.p1_evidence(raw_with({"state":"missing","count":0,"latest":None,
                                              "latest_attempt":None,"latest_complete":None,
                                              "files":0,"bytes":0}),now)["backup"]
        self.assertEqual((missing["availability"],missing["freshness"]),("not-verified","missing"))
        self.assertIsNone(missing["source_commit"])

    def test_p2_evidence_qa_scope_and_bounded_execution_counts(self):
        now=dt.datetime(2026,12,7,14,40,tzinfo=dt.timezone.utc)
        counts={k:0 for k in portal.P2_EXECUTIONS}
        counts["SUCCEEDED"]=10
        raw={"schema":"bakata-control-p2-v1","captured":now.isoformat(),
             "agents":{"scope":"qa","schedule":"DISABLED",
                       "executions":{"sample_count":10,"counts":counts,"latest_start":now.isoformat()},
                       "alarms":{"runtime-errors":"ALARM","unknown-alarm":"OK"},
                       "secret":"never-show","execution_authorized":True}}
        result=portal.p2_evidence(raw,now)
        self.assertEqual(result["state"],"fresh")
        self.assertEqual(result["agents"]["executions"]["counts"]["SUCCEEDED"],10)
        self.assertEqual(result["agents"]["alarms"],{"runtime-errors":"ALARM"})
        self.assertNotIn("never-show",json.dumps(result))
        self.assertNotIn("execution_authorized",json.dumps(result))
        self.assertEqual(portal.p2_evidence(raw,now+dt.timedelta(minutes=6))["state"],"stale")
        counts["SUCCEEDED"]=11
        self.assertIsNone(portal.p2_evidence(raw,now)["agents"]["executions"])
        raw["agents"]["scope"]="production"
        self.assertEqual(portal.p2_evidence(raw,now)["state"],"unknown")

    def test_p2_collector_fixed_sources(self):
        def read(profile,*args):
            if args[:2]==("scheduler","get-schedule"):
                return {"Name":collect_p2.SCHEDULE,"GroupName":"default","Target":{"Arn":collect_p2.MACHINE},"State":"DISABLED"}
            if args[:2]==("stepfunctions","list-executions"):
                return {"executions":[{"stateMachineArn":collect_p2.MACHINE,"status":"SUCCEEDED","startDate":"2026-12-05T22:44:44Z"}]}
            if args[:2]==("cloudwatch","describe-alarms"):
                return {"MetricAlarms":[{"AlarmName":"bakata-bba-qa-runtime-errors","StateValue":"OK"},{"AlarmName":"unrelated","StateValue":"ALARM"}]}
            raise AssertionError("unexpected API")
        with patch.object(collect_p2,"aws",side_effect=read):
            result=collect_p2.agents("fixture")
        self.assertEqual(result["scope"],"qa")
        self.assertEqual(result["schedule"],"DISABLED")
        self.assertEqual(result["executions"]["sample_count"],1)
        self.assertEqual(result["alarms"],{"runtime-errors":"OK"})

    def test_unified_collection_isolated_failure_and_cost_opt_in(self):
        calls=[]
        def runner(cmd,**kwargs):
            key=cmd[1].split("/")[-1].replace("collect_","").replace(".py","")
            key=Path(cmd[1]).stem.removeprefix("collect_")
            calls.append((key,cmd))
            if key=="p0":
                return Mock(returncode=1,stdout=b"private")
            return Mock(returncode=0,stdout=json.dumps({"evidence":{"schema":"bakata-control-"+key+"-v1","captured":"2026-12-07T14:40:00Z"},"published_version":"v1"}))
        result=collect_all.collect("all","fixture",True,True,runner=runner)
        self.assertEqual(result["decision"],"partial")
        self.assertEqual([k for k,_ in calls],["p0","p1","p2"])
        self.assertEqual([k for k,cmd in calls if "--costs" in cmd],["p1"])
        self.assertEqual(result["collectors"]["p2"]["state"],"published")
        self.assertNotIn("private",json.dumps(result))
        with self.assertRaises(ValueError):
            collect_all.collect("fast","fixture",costs=True,runner=runner)

    def test_cloud_collectors_privilege_and_schedule_contract(self):
        root=ROOT/"infra/ops-control"
        template=json.loads((root/"collectors-template.json").read_text())
        self.assertEqual(template["Parameters"]["EnableCollection"]["Default"],"false")
        self.assertLess(len((root/"collectors-template.json").read_bytes()),51200)
        r=template["Resources"]
        code=(root/"cloud_collector.py").read_text()
        import importlib.util
        spec=importlib.util.spec_from_file_location("package_collectors",root/"package_collectors.py")
        pack=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pack)
        self.assertEqual(pack.render(template,code),(root/"collectors-template.json").read_text())
        expected={"Fast":{"p0","p2"},"Slow":{"p1"},"Billing":{"billing"}}
        for mode,keys in expected.items():
            props=r[mode+"Function"]["Properties"]
            self.assertEqual(props["Code"]["ZipFile"],pack.inline(code,mode))
            self.assertNotIn("ReservedConcurrentExecutions",props)
            self.assertEqual(props["Timeout"],60)
            self.assertEqual(r[mode+"Schedule"]["Properties"]["State"],{"Fn::If":["CollectEnabled","ENABLED","DISABLED"]})
            statements=r[mode+"Role"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
            actions={a for st in statements for a in ([st["Action"]] if isinstance(st["Action"],str) else st["Action"])}
            self.assertFalse(any(a.startswith(("ssm:","iam:","sts:","secretsmanager:")) for a in actions))
            writes=[st for st in statements if st["Action"]=="s3:PutObject"]
            self.assertEqual(len(writes),1)
            self.assertEqual({a.split("/")[-2] for a in writes[0]["Resource"]},keys)
            self.assertNotIn("s3:DeleteObject",actions)
            cas=[st for st in statements if st["Action"]=="s3:ListBucket" and st["Resource"]=="arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3"]
            self.assertEqual(len(cas),1)
            self.assertEqual(set(cas[0]["Condition"]["StringEquals"]["s3:prefix"]),{"observability/"+k+"/current.json" for k in keys})
            reads=[st for st in statements if st["Action"]=="s3:GetObject"]
            self.assertEqual(len(reads),1)
            self.assertTrue(set(writes[0]["Resource"]).issubset(reads[0]["Resource"]))
            self.assertEqual(r[mode+"Async"]["Properties"]["MaximumRetryAttempts"],0)
        self.assertEqual(r["FastSchedule"]["Properties"]["ScheduleExpression"],"rate(2 minutes)")
        self.assertEqual(r["SlowSchedule"]["Properties"]["ScheduleExpression"],"rate(30 minutes)")
        self.assertEqual(r["BillingSchedule"]["Properties"]["ScheduleExpression"],"cron(5 3 * * ? *)")
        host=r["HostWriter"]["Properties"]
        self.assertEqual(host["Policies"][0]["PolicyDocument"]["Statement"][0]["Action"],"s3:PutObject")
        self.assertEqual(host["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"]["aws:userid"],"AROA3ESXQZXLTSJCD7ULG:mi-00a0a0f9c8820db5c")
        self.assertIn("ProtectSystem=strict",(root/"bakata-control-host.service").read_text())
        self.assertIn("Persistent=false",(root/"bakata-control-host.timer").read_text())

    def test_collectors_bind_current_production_identity(self):
        from bakata_ops_targets import destination
        prod = destination("production")
        self.assertEqual(collect_p0.NODE, prod.managed_instance)
        self.assertEqual(collect_p0.HOST, prod.hostname)
        self.assertIn(f'hostname -s)" = {prod.hostname}', collect_p0.HOST_COMMAND)
        root = ROOT/"infra/ops-control"
        observer = (root/"host_observer.py").read_text()
        self.assertIn('SOURCE_ROLE="BakataProdSSMRole"', observer)
        self.assertIn("def caller_identity(sts):", observer)
        self.assertIn("sts.get_caller_identity()", observer)
        self.assertIn("def local_hostname():", observer)
        self.assertIn("socket.gethostname()", observer)
        self.assertNotIn(prod.managed_instance, observer)
        self.assertNotIn(prod.hostname, observer)
        for name in ("collect_p0.py", "host_observer.py"):
            text = (root/name).read_text()
            for retired in ("mi-03c850e1e5e8f0cc5", "mi-071156ed6317fad48",
                            "ip-172-26-1-7", "ip-172-26-0-229"):
                self.assertNotIn(retired, text)

    def test_host_observer_matches_recovery_runtime(self):
        root = ROOT / "infra/ops-control"
        observer = (root / "host_observer.py").read_text()
        self.assertIn("/run/lock/bakata-candidate-ops.lock", observer)
        self.assertIn("/var/lib/bakata/production/installation-in-progress", observer)
        self.assertIn("grep -qw /var/www/html", observer)
        self.assertIn("*mariadb*|*mysql*", observer)
        self.assertIn('test -z "$wp" || exit 3', observer)
        self.assertIn('test -z "$db" || exit 3', observer)
        self.assertIn("related=verified", observer)
        self.assertEqual(observer.count("echo pointer=verified"), 1)
        self.assertIn('if [ "$count" = 1 ] && printf', observer)
        self.assertNotIn("bakata.purpose=isolated-wp-recovery", observer)
        self.assertIn("/srv/bakata/releases/", observer)
        self.assertIn("mariadb-admin", observer)
        self.assertNotIn("/var/lib/bakata-production-release", observer)
        self.assertNotIn("bakata-wordpress-1", observer)
        self.assertNotIn("bakata-db-1", observer)
        self.assertNotIn("/home/ubuntu/bakata", observer)
        unit = (root / "bakata-control-host.service").read_text()
        self.assertNotIn("/root/.aws", unit)
        self.assertIn("HOME=/root", unit)
        self.assertIn("ProtectSystem=strict", unit)

    def test_packaged_collectors_execute_only_their_mode(self):
        import types
        template=json.loads((ROOT/"infra/ops-control/collectors-template.json").read_text())
        boto=types.ModuleType("boto3")
        boto.client=Mock(side_effect=AssertionError("unexpected AWS request"))
        config=types.ModuleType("botocore.config")
        config.Config=Mock()
        fixtures={
            "fast":({"fresh_host":Mock(return_value={"commit":"a"*40}),
                     "probe":Mock(return_value="healthy"),
                     "ci":Mock(return_value=[{}, {}, {}]),
                     "agents":Mock(return_value={"executions":[],"schedule":"DISABLED",
                                                 "alarms":dict.fromkeys(range(4),"OK")})},["p0","p2"]),
            "slow":({"backup":Mock(return_value={"state":"inventory-complete"}),
                     "cached_cost":Mock(return_value=None),
                     "repository_activity":Mock(return_value=None)},["p1"]),
            "billing":({"costs":Mock(return_value=None)},["billing"]),
        }
        with patch.dict(sys.modules,{"boto3":boto,"botocore.config":config}):
            for mode,(stubs,keys) in fixtures.items():
                with self.subTest(mode=mode):
                    ns={}
                    source=template["Resources"][mode.title()+"Function"]["Properties"]["Code"]["ZipFile"]
                    exec(compile(source,"<packaged-"+mode+">","exec"),ns)
                    for name,stub in stubs.items():
                        self.assertTrue(callable(ns.get(name)),name)
                        ns[name]=stub
                    ns["write"]=Mock()
                    ns["client"]=Mock(side_effect=AssertionError("unexpected AWS request"))
                    with patch.dict(os.environ,{"MODE":mode}):
                        self.assertEqual(ns["handler"]({},None),{"state":"published","mode":mode})
                    self.assertEqual([c.args[0] for c in ns["write"].call_args_list],keys)
                    for key,call in zip(keys,ns["write"].call_args_list):
                        self.assertEqual(call.args[1]["schema"],"bakata-control-"+key+"-v1")
                    ns["write"].reset_mock()
                    for stub in stubs.values(): stub.reset_mock()
                    for wrong in set(fixtures)-{mode}:
                        with patch.dict(os.environ,{"MODE":wrong}):
                            with self.assertRaisesRegex(ValueError,"wrong collector mode"):
                                ns["handler"]({},None)
                    ns["write"].assert_not_called()
                    ns["client"].assert_not_called()
                    for stub in stubs.values(): stub.assert_not_called()
        boto.client.assert_not_called()

    def test_cloud_evidence_source_age_and_billing_cadence(self):
        import importlib.util
        import types
        boto=types.ModuleType("boto3")
        config=types.ModuleType("botocore.config")
        config.Config=Mock()
        errors=types.ModuleType("botocore.exceptions")
        errors.ClientError=Exception
        with patch.dict(sys.modules,{"boto3":boto,"botocore.config":config,"botocore.exceptions":errors}):
            spec=importlib.util.spec_from_file_location("cloud_fixture",ROOT/"infra/ops-control/cloud_collector.py")
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        now=dt.datetime(2026,12,7,16,0,tzinfo=dt.timezone.utc)
        host={"schema":"bakata-control-host-v1","captured":now.isoformat(),"production":{"commit":"a"*40,"tracked":"clean","pointer":"verified","mounts":"verified","release_marker":"clear","wordpress":"healthy","database":"unhealthy","hostname":"ip-172-26-7-217","node_id":"mi-00a0a0f9c8820db5c","containers":{"wordpress":{"name":"bakata-cutover-wp","status":"running"},"mariadb":{"name":"bakata-cutover-db","status":"exited"},"proxy":{"name":"p","status":"bogus"}}}}
        with patch.object(module,"read",return_value=host):
            fresh=module.fresh_host(now)
            self.assertEqual(fresh["commit"],"a"*40)
            self.assertEqual(fresh["database"],"unhealthy")
            self.assertEqual(fresh["observed_at"],now.isoformat())
            self.assertEqual(fresh["host_captured"],now.isoformat())
            self.assertEqual(fresh["hostname"],"ip-172-26-7-217")
            self.assertEqual(fresh["node_id"],"mi-00a0a0f9c8820db5c")
            self.assertEqual(fresh["containers"]["proxy"],{"name":"p","status":"unknown"})
            self.assertNotIn("resources",module.fresh_host(now))
            self.assertNotIn("catalog",module.fresh_host(now))
            host["production"]["catalog"]={"source":"wp-visible-catalog","products":2}
            self.assertEqual(module.fresh_host(now)["catalog"],host["production"]["catalog"])
            host["production"]["resources"]={"captured":now.isoformat(),"cpu_pct":25}
            self.assertEqual(module.fresh_host(now)["resources"],host["production"]["resources"])
            with self.assertRaises(ValueError):
                module.fresh_host(now+dt.timedelta(seconds=181))
            # Host-ahead tolerance is -30s (not -15s).
            ahead=dict(host,captured=(now+dt.timedelta(seconds=20)).isoformat())
            with patch.object(module,"read",return_value=ahead):
                self.assertEqual(module.fresh_host(now)["observed_at"],ahead["captured"])
            ahead=dict(host,captured=(now+dt.timedelta(seconds=31)).isoformat())
            with patch.object(module,"read",return_value=ahead):
                with self.assertRaises(ValueError):
                    module.fresh_host(now)
            host["production"]["pointer"]="unknown"
            self.assertNotIn("commit",module.fresh_host(now))
            self.assertNotIn("catalog",module.fresh_host(now))
        ce=Mock()
        ce.get_cost_and_usage.return_value={"ResultsByTime":[
            {"TimePeriod":{"Start":"2026-12-01","End":"2026-12-02"},"Estimated":False,"Groups":[{"Keys":["Amazon Lightsail"],"Metrics":{"UnblendedCost":{"Amount":"1.25","Unit":"USD"}}}]},
            {"TimePeriod":{"Start":"2026-12-02","End":"2026-12-03"},"Estimated":True,"Groups":[{"Keys":["Amazon Bedrock"],"Metrics":{"UnblendedCost":{"Amount":"0.75","Unit":"USD"}}}]}]}
        with patch.object(module,"client",return_value=ce):
            cost=module.costs(dt.date(2026,12,3))
            self.assertEqual(cost["usd_micros"],2000000)
            self.assertEqual([r["usd_micros"] for r in cost["daily"]],[1250000,750000])
            self.assertTrue(cost["estimated"])
            ce.get_cost_and_usage.assert_called_once()
            self.assertEqual(ce.get_cost_and_usage.call_args.kwargs["Granularity"],"DAILY")
            ce.get_cost_and_usage.return_value["NextPageToken"]="unread"
            with self.assertRaises(ValueError): module.costs(dt.date(2026,12,3))
        rows=[{"workflow_id":431132324,"id":i,"head_sha":"a"*40,"head_branch":"main","head_repository":{"full_name":module.REPO},
               "repository":{"full_name":module.REPO},"status":"completed","conclusion":"success"} for i in range(10,0,-1)]
        with patch.object(module,"get",return_value=json.dumps({"workflow_runs":rows}).encode()) as get:
            observed=module.ci()
            self.assertEqual(len(observed),1)
            self.assertEqual([r["run_id"] for r in observed[0]["history"]],[10,9,8,7,6])
            get.assert_called_once()
        census_run={"id":42,"run_attempt":1,"head_sha":"a"*40,
                    "path":".github/workflows/ci.yml","head_branch":"main",
                    "repository":{"full_name":module.REPO},
                    "head_repository":{"full_name":module.REPO},
                    "event":"push","status":"completed","conclusion":"success"}
        census_artifact={"name":"census-release-offline_contracts-42-1","id":17,
                         "expired":False,"digest":"sha256:"+"b"*64,
                         "workflow_run":{"id":42,"head_sha":"a"*40,"head_branch":"main",
                                         "repository_id":1472601840,"head_repository_id":1472601840}}
        listing={"artifacts":[census_artifact],"total_count":1}
        def get_repo(url,*args):
            if "/pulls?" in url: return json.dumps([{"number":254,"draft":True,"updated_at":now.isoformat(),"state":"open","base":{"ref":"main","repo":{"full_name":module.REPO}}}]).encode()
            if url.endswith("/releases/latest"): raise ValueError("unavailable")
            if url.endswith("/commits/main"): return json.dumps({"sha":"a"*40}).encode()
            if url.endswith("/actions/workflows/bpr-release-artifact.yml/runs?branch=main&per_page=10"):
                return json.dumps({"workflow_runs":[]}).encode()
            if url.endswith("/actions/workflows/ci.yml/runs?branch=main&per_page=1"):
                return json.dumps({"workflow_runs":[census_run]}).encode()
            if url.endswith("/actions/runs/42/artifacts?per_page=100"):
                return json.dumps(listing).encode()
            raise AssertionError(url)
        with patch.object(module,"get",side_effect=get_repo) as get:
            repo=module.repository_activity(now)
            self.assertEqual(repo["pulls"][0]["number"],254)
            self.assertIsNone(repo["release"])
            self.assertEqual(repo["main"]["sha"],"a"*40)
            self.assertEqual(repo["census_artifact"],{"run_id":42,"attempt":1,"sha":"a"*40,
                             "ci_state":"success","artifact_state":"listed","artifact_id":17})
            self.assertEqual(get.call_count,6)
            census_artifact["expired"]=True
            self.assertEqual(module.repository_activity(now)["census_artifact"]["artifact_state"],"expired")
            census_artifact["expired"]=False
            census_artifact["workflow_run"]["head_sha"]="c"*40
            result=module.repository_activity(now)["census_artifact"]
            self.assertEqual(result["artifact_state"],"unknown")
            self.assertIsNone(result["artifact_id"])
            census_artifact["workflow_run"]["head_sha"]="a"*40
            listing["total_count"]=2
            self.assertEqual(module.repository_activity(now)["census_artifact"]["artifact_state"],"unknown")
            listing.update(artifacts=[],total_count=0)
            self.assertEqual(module.repository_activity(now)["census_artifact"]["artifact_state"],"missing")
            census_run.update(status="in_progress",conclusion=None)
            get.reset_mock()
            result=module.repository_activity(now)["census_artifact"]
            self.assertEqual(result["ci_state"],"pending")
            self.assertEqual(result["artifact_state"],"unknown")
            self.assertEqual(get.call_count,5)
            census_run["head_branch"]="feature"
            self.assertIsNone(module.repository_activity(now)["census_artifact"])
        store_run={"id":55,"run_attempt":2,"head_sha":"d"*40,"display_title":"BPR release artifact "+"a"*40,
                   "path":".github/workflows/bpr-release-artifact.yml","head_branch":"main","event":"workflow_dispatch",
                   "repository":{"id":1472601840},"head_repository":{"id":1472601840},"status":"completed","conclusion":"success"}
        store_artifact={"id":56,"name":"bpr-release-"+"a"*40+"-55-2","expired":False,
                        "digest":"sha256:"+"e"*64,"expires_at":(now+dt.timedelta(days=1)).isoformat(),
                        "workflow_run":{"id":55,"head_sha":"d"*40,"head_branch":"main","repository_id":1472601840,"head_repository_id":1472601840}}
        def get_store(url,*args):
            if "/bpr-release-artifact.yml/runs?" in url: return json.dumps({"workflow_runs":[store_run]}).encode()
            if "/actions/runs/55/artifacts?" in url: return json.dumps({"total_count":1,"artifacts":[store_artifact]}).encode()
            return get_repo(url,*args)
        with patch.object(module,"get",side_effect=get_store):
            repo=module.repository_activity(now)
            row=repo["store_artifacts"][0]
            self.assertEqual(row["sha"],"a"*40)
            self.assertEqual(row["builder_sha"],"d"*40)
            self.assertEqual(row["artifact_state"],"listed")
            row["deployment_authorized"]=True
            clean=portal.repository_evidence(repo,now,now)["store_artifacts"][0]
            self.assertEqual(clean["scope"],"inventory-only")
            self.assertNotIn("deployment_authorized",clean)
            self.assertEqual(clean["github_digest"],"sha256:"+"e"*64)
            row["expires_at"]=(now-dt.timedelta(seconds=1)).isoformat()
            self.assertEqual(portal.repository_evidence(repo,now,now)["store_artifacts"][0]["artifact_state"],"expired")
            store_artifact["workflow_run"]["head_sha"]="a"*40
            self.assertEqual(module.repository_activity(now)["store_artifacts"][0]["artifact_state"],"unknown")
            store_artifact["workflow_run"]["head_sha"]="d"*40
            store_artifact["name"]="bpr-release-"+"a"*40+"-55-1"
            self.assertEqual(module.repository_activity(now)["store_artifacts"][0]["artifact_state"],"missing")
            store_artifact["name"]="bpr-release-"+"a"*40+"-55-2"
            store_artifact["expired"]=True
            self.assertEqual(module.repository_activity(now)["store_artifacts"][0]["artifact_state"],"expired")
            store_run["event"]="pull_request"
            self.assertEqual(module.repository_activity(now)["store_artifacts"],[])
        bill={"schema":"bakata-control-billing-v1","captured":now.isoformat(),"costs":{"start":"2026-12-01","end_exclusive":"2026-12-07","usd_micros":1}}
        with patch.object(module,"read",return_value=bill):
            self.assertEqual(module.cached_cost(now)["usd_micros"],1)
            self.assertIsNone(module.cached_cost(now+dt.timedelta(hours=31)))
        # An older invocation or duplicate must not overwrite newer evidence.
        import io
        import hashlib
        import base64
        data={"schema":"bakata-control-p0-v1","captured":now.isoformat()}
        s=Mock()
        objkey="observability/p0/current.json"
        def stored(stamp):
            raw=json.dumps(dict(data,captured=stamp.isoformat())).encode()
            return {"Body":io.BytesIO(raw),"ContentLength":len(raw),"ChecksumSHA256":base64.b64encode(hashlib.sha256(raw).digest()).decode(),"VersionId":"old-version"}
        def put(**kw):
            return {"VersionId":"new-version","ChecksumSHA256":kw["ChecksumSHA256"]}
        s.put_object.side_effect=put
        with patch.object(module,"client",return_value=s):
            s.list_objects_v2.return_value={"Contents":[]}
            self.assertEqual(module.write("p0",data),"new-version")
            self.assertEqual(s.put_object.call_args.kwargs["IfNoneMatch"],"*")
            s.put_object.reset_mock()
            s.list_objects_v2.return_value={"Contents":[{"Key":objkey,"ETag":'"old"'}]}
            s.get_object.return_value=stored(now)
            self.assertEqual(module.write("p0",data),"old-version")
            s.put_object.assert_not_called()
            s.get_object.return_value=stored(now+dt.timedelta(seconds=5))
            self.assertEqual(module.write("p0",data),"old-version")
            s.put_object.assert_not_called()
            s.get_object.return_value=stored(now-dt.timedelta(seconds=1))
            self.assertEqual(module.write("p0",data),"new-version")
            self.assertEqual(s.put_object.call_args.kwargs["IfMatch"],'"old"')
            self.assertEqual(s.get_object.call_args.kwargs["IfMatch"],'"old"')
            s.get_object.return_value=stored(now-dt.timedelta(seconds=1))
            s.put_object.side_effect=RuntimeError("precondition failed")
            with self.assertRaises(RuntimeError):
                module.write("p0",data)
        with patch.dict(os.environ,{"MODE":"slow"}),patch.object(module,"backup",return_value={"state":"inventory-complete"}),patch.object(module,"cached_cost",return_value=None),patch.object(module,"repository_activity",return_value=None),patch.object(module,"write") as write,patch.object(module,"costs",side_effect=AssertionError("billing called")):
            self.assertEqual(module.handler({},None)["state"],"published")
            self.assertEqual(write.call_args.args[0],"p1")
            self.assertEqual(write.call_args.args[1]["release"]["decision"],"blocked")

    def test_template_security_and_package(self):
        r=json.loads((ROOT/"infra/ops-control/template.json").read_text())["Resources"]
        self.assertEqual(r["OverviewRoute"]["Properties"]["AuthorizationType"],"JWT")
        self.assertEqual(r["OverviewRoute"]["Properties"]["AuthorizationScopes"],["bakata-control/read"])
        self.assertEqual({k for k,v in r.items() if v["Type"]=="AWS::ApiGatewayV2::Route"},{"HomeRoute","AppRoute","ConfigRoute","OverviewRoute","PrepareReleaseRoute","CreateReleaseRequestRoute","ReadReleaseRequestRoute"})
        self.assertTrue(r["Users"]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])
        self.assertEqual(r["Users"]["Properties"]["MfaConfiguration"],"ON")
        self.assertEqual(r["Client"]["Properties"]["AllowedOAuthFlows"],["code"])
        self.assertEqual(r["Stage"]["Properties"]["DefaultRouteSettings"]["ThrottlingBurstLimit"],4)
        for kind in ("Shell","Data"):
            self.assertNotIn("ReservedConcurrentExecutions",r[kind+"Function"]["Properties"])
            statements=r[kind+"Role"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
            actions={x for statement in statements for x in statement["Action"]}
            expected={"logs:CreateLogStream","logs:PutLogEvents"}
            if kind=="Data":expected|={"lightsail:GetInstances","lightsail:GetStaticIps","lightsail:GetInstanceSnapshots","s3:GetObject","s3:ListBucket","secretsmanager:GetSecretValue"}
            self.assertEqual(actions,expected)
        statements=r["DataRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        secret=[s for s in statements if s.get("Action")==["secretsmanager:GetSecretValue"]]
        self.assertEqual(secret,[{"Effect":"Allow","Action":["secretsmanager:GetSecretValue"],
                                  "Resource":{"Ref":"GitHubAppSecretArn"}}])
        backup=[s for s in statements if s.get("Sid") in ("BackupReceiptsReadOnly","BackupReceiptObjectsOnly")]
        self.assertEqual([s["Sid"] for s in backup],["BackupReceiptsReadOnly","BackupReceiptObjectsOnly"])
        self.assertEqual(backup[0]["Condition"]["StringLike"]["s3:prefix"],["rehearsals/","rehearsals/*"])
        self.assertEqual(backup[0]["Condition"]["StringEquals"]["s3:ResourceAccount"],{"Ref":"AWS::AccountId"})
        receipts=str(backup[1]["Resource"])
        for name in ("receipt.json","remote-receipt.json","restore-drill-receipt.json"):
            self.assertIn(name,receipts)
        self.assertNotIn("database.sql.gz",receipts)
        self.assertNotIn("wordpress.tar.gz",receipts)
        self.assertNotIn("rehearsals/*\"",receipts.replace("/rehearsals/",""))
        variables=r["DataFunction"]["Properties"]["Environment"]["Variables"]
        self.assertEqual(variables["GITHUB_APP_SECRET_ARN"],{"Ref":"GitHubAppSecretArn"})
        self.assertEqual((variables["GITHUB_APP_ID"],variables["GITHUB_INSTALLATION_ID"]),("6122381","190603086"))
        self.assertNotIn("GITHUB_TOKEN",variables)
        self.assertNotIn("GITHUB_APP_SECRET_ARN",r["ShellFunction"]["Properties"]["Environment"]["Variables"])
        with tempfile.TemporaryDirectory() as tmp:
            a,b=Path(tmp)/"a.zip",Path(tmp)/"b.zip"
            self.assertEqual(build(a),build(b))
            with zipfile.ZipFile(a) as z:self.assertEqual(set(z.namelist()),set(FILES))

    def test_data_role_portal_release_ops_read_policy(self):
        r=json.loads((ROOT/"infra/ops-control/template.json").read_text())["Resources"]
        policies=r["DataRole"]["Properties"]["Policies"]
        self.assertEqual([p["PolicyName"] for p in policies],
                         ["ReadOnlyPortalData","BakataControlPortalReleaseOpsRead"])
        document=policies[1]["PolicyDocument"]
        self.assertEqual(document["Version"],"2012-10-17")
        prefix="arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/"
        self.assertEqual(document["Statement"],[{
            "Effect":"Allow",
            "Action":["s3:GetObject"],
            "Resource":[prefix+"ledger.jsonl",
                        prefix+"production/dispatch-latch.json",
                        prefix+"production/dispatch-history/*.json",
                        prefix+"production/dispatch-closeout/*.json",
                        prefix+"production/receipts/*.json",
                        prefix+"production/requests/*.json"],
            "Condition":{"StringEquals":{"s3:ResourceAccount":"765761474007"}}}])
        actions={a for s in document["Statement"] for a in s["Action"]}
        self.assertEqual(actions,{"s3:GetObject"})


class ReleaseRequestApiTests(unittest.TestCase):
    def setUp(self):
        import release_request_api as api
        self.api=api
        self.sub="12345678-1234-1234-1234-123456789abc"
        self.clock=dt.datetime(2026,12,11,15,0,tzinfo=dt.timezone.utc)
        self.pins={"sha":"a"*40,"target":"production","ci_run":5,"ci_attempt":1,
                   "publisher_run":7,"publisher_attempt":2,"artifact_id":9,
                   "github_digest":"sha256:"+"b"*64}
        self.store=Mock()
        self.store.create.side_effect=lambda row:(row,True)
        self.github=Mock()

    def request(self, route, body=None, **claims):
        e=event(**{"cognito:groups":"[bakata-control-operators]",
                   "scope":"openid bakata-control/release-request","sub":self.sub,**claims})
        e.update(routeKey=route,headers={"content-type":"application/json"},
                 body=json.dumps(body) if body is not None else None)
        return e

    def handle(self,e,**overrides):
        args=dict(github=self.github,storage=self.store,issuer="issuer",client_id="client",
                  owner_sub=self.sub,now=self.clock)
        args.update(overrides)
        prepared=dict(self.pins,eligibility={"eligible":False,"reasons":["operator-approval-required"]})
        with patch.object(self.api,"prepare",return_value=prepared):
            return self.api.handle(e,**args)

    def test_owner_confirmation_and_pin_binding(self):
        e=self.request(self.api.CREATE,dict(self.pins,authorization="AUTORIZO DESPLEGAR EN PRODUCCION"))
        r=self.handle(e)
        self.assertEqual(r["statusCode"],201)
        row=json.loads(r["body"])
        self.assertEqual(row["state"],"blocked")
        self.assertFalse(row["deployment_authorized"])
        self.assertNotIn("operator_sub",row)
        saved=self.store.create.call_args.args[0]
        self.assertEqual(saved["operator_sub"],self.sub)
        self.assertNotIn("authorization",saved)
        for key,value in (("ci_run",True),("ci_attempt",2),("github_digest","sha256:"+"c"*64),
                          ("sha","d"*40),("target","qa"),("authorization","yes")):
            self.store.reset_mock()
            body=dict(self.pins,authorization="AUTORIZO DESPLEGAR EN PRODUCCION")
            body[key]=value
            self.assertIn(self.handle(self.request(self.api.CREATE,body))["statusCode"],(400,409))
            self.store.create.assert_not_called()

    def test_reader_and_wrong_owner_never_access_storage(self):
        for claims in ({"cognito:groups":"[bakata-control-readers]"},
                       {"scope":"bakata-control/read"},{"token_use":"id"},{"iss":"wrong"},
                       {"client_id":"wrong"},{"sub":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
                       {"cognito:groups":"[bakata-control-operators-other]"}):
            e=self.request(self.api.CREATE,dict(self.pins,authorization="AUTORIZO DESPLEGAR EN PRODUCCION"),**claims)
            self.assertEqual(self.handle(e)["statusCode"],403)
        self.assertEqual(self.handle(self.request(self.api.PREPARE,{"sha":"a"*40,"target":"production"}),owner_sub=None)["statusCode"],403)
        self.store.create.assert_not_called()
        self.github.assert_not_called()

    def test_prepare_uses_fresh_provenance_readers(self):
        a=self.api
        with patch.object(a.center,"ancestry",return_value={"on_main":True}) as ancestry, \
             patch.object(a.center,"full_ci",return_value={"verified":True,"run_id":5,"attempt":1}) as ci, \
             patch.object(a.center,"store_artifact",return_value={"state":"listed","artifact_id":9,
                        "run_id":7,"attempt":2,"github_digest":self.pins["github_digest"]}) as artifact, \
             patch.object(a.center,"deployed",return_value={"sha":"b"*40}) as deployed:
            # Adapter-blocked (production) is distinct: pins are returned for
            # consultation, eligibility is false with that exact reason.
            self.assertEqual(a.prepare(self.github,"a"*40,self.clock),
                             dict(self.pins,eligibility={"eligible":False,
                                  "reasons":["operator-approval-required"]}))
            for method in (ancestry,ci,artifact):
                method.assert_called_once_with(self.github,"a"*40)
            deployed.assert_called_once_with(self.github,"production")
            # Already-deployed is an additional, distinct eligibility reason.
            deployed.return_value={"sha":"a"*40}
            result=a.prepare(self.github,"a"*40,self.clock)
            self.assertEqual(result["eligibility"],
                             {"eligible":False,"reasons":["operator-approval-required","already-deployed"]})
            # A failed deployed read degrades to unknown and forces
            # ineligibility; it never claims "not already deployed".
            deployed.side_effect=RuntimeError("deployments unavailable")
            result=a.prepare(self.github,"a"*40,self.clock)
            self.assertEqual(result["eligibility"],
                             {"eligible":False,"reasons":["operator-approval-required","eligibility-unverified"]})
            deployed.side_effect=None
            ci.return_value={"verified":False}
            with self.assertRaises(a.Conflict):
                a.prepare(self.github,"a"*40,self.clock)

    def test_prepare_handle_surfaces_eligibility(self):
        e=self.request(self.api.PREPARE,{"sha":"a"*40,"target":"production"})
        r=self.handle(e)
        self.assertEqual(r["statusCode"],200)
        body=json.loads(r["body"])
        self.assertEqual(body["eligibility"],
                         {"eligible":False,"reasons":["operator-approval-required"]})
        self.assertFalse(body["deployment_authorized"])
        self.assertFalse(body["execution_enabled"])
        self.assertFalse(body["artifact_bytes_verified"])
        # A prepare result without valid eligibility fails closed in handle().
        with patch.object(self.api,"prepare",return_value=self.pins):
            r=self.api.handle(e,github=self.github,storage=self.store,issuer="issuer",
                              client_id="client",owner_sub=self.sub,now=self.clock)
        self.assertEqual(json.loads(r["body"])["eligibility"],
                         {"eligible":False,"reasons":["eligibility-unverified"]})

    def test_prepare_full_contract_through_real_github_transport(self):
        from test_bci_topology import EIGHT, V2, fixture_source
        from test_bakata_ops_release_center import ci_run
        a=self.api
        sha=self.pins["sha"]
        run=ci_run(rid=self.pins["ci_run"],attempt=self.pins["ci_attempt"],sha=sha)
        jobs=[{"run_id":run["id"],"run_attempt":run["run_attempt"],
               "name":name,"status":"completed","conclusion":"success"}
              for name in (*EIGHT,"checks")]
        publisher={"id":self.pins["publisher_run"],"run_attempt":self.pins["publisher_attempt"],
                   "head_branch":"main","event":"workflow_dispatch","status":"completed","conclusion":"success",
                   "path":".github/workflows/bpr-release-artifact.yml",
                   "display_title":f"BPR release artifact {sha}","repository":{"full_name":a.center.REPO}}
        artifact={"id":self.pins["artifact_id"],"name":f"bpr-release-{sha}-7-2",
                  "expired":False,"digest":self.pins["github_digest"]}
        endpoints=[]
        def open_fixture(req,timeout):
            self.assertEqual(req.get_method(),"GET")
            self.assertEqual(req.get_header("Authorization"),"Bearer fixture-token")
            root="https://api.github.com/repos/donardi-1997/bakata/"
            self.assertTrue(req.full_url.startswith(root))
            path=req.full_url[len(root):]
            endpoints.append(path)
            if path==f"compare/{sha}...main":
                payload={"status":"identical"}
            elif path==f"actions/workflows/ci.yml/runs?head_sha={sha}&per_page=20":
                payload={"workflow_runs":[run]}
            elif path.startswith("contents/"):
                payload=fixture_source(path,sha,EIGHT,V2)
            elif path=="actions/runs/5/attempts/1/jobs?per_page=100":
                payload={"total_count":len(jobs),"jobs":jobs}
            elif path=="actions/workflows/bpr-release-artifact.yml/runs?branch=main&event=workflow_dispatch&per_page=30":
                payload={"workflow_runs":[publisher]}
            elif path=="actions/runs/7/artifacts?per_page=100":
                payload={"total_count":1,"artifacts":[artifact]}
            elif path=="deployments?environment=production&per_page=5":
                payload=[]
            else:
                raise AssertionError(path)
            response=Mock()
            response.__enter__=Mock(return_value=Mock(read=Mock(return_value=json.dumps(payload).encode())))
            response.__exit__=Mock(return_value=False)
            return response
        def github(path):
            return portal.github_fetch(path,authorization="fixture-token")
        e=self.request(a.PREPARE,{"sha":sha,"target":"production"})
        with patch("urllib.request.urlopen",side_effect=open_fixture):
            result=a.handle(e,github=github,storage=self.store,issuer="issuer",client_id="client",
                            owner_sub=self.sub,now=self.clock)
        self.assertEqual(result["statusCode"],200,result)
        self.assertEqual(json.loads(result["body"]),dict(
                         self.pins,eligibility={"eligible":False,"reasons":["operator-approval-required"]},
                         deployment_authorized=False,
                         artifact_bytes_verified=False,execution_enabled=False))
        self.assertEqual(endpoints.count(f"compare/{sha}...main"),2)
        self.assertEqual(endpoints.count("deployments?environment=production&per_page=5"),1)
        self.assertEqual(len(endpoints),9)
        self.store.create.assert_not_called()
        self.store.get.assert_not_called()

    def test_read_owner_and_body_limits(self):
        row=self.api.reservation(self.pins,self.sub,self.clock)
        e=self.request(self.api.READ)
        e["pathParameters"]={"correlation_id":row["correlation_id"]}
        self.store.get.return_value=row
        self.assertEqual(self.handle(e)["statusCode"],200)
        self.store.get.return_value=dict(row,operator_sub="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
        self.assertEqual(self.handle(e)["statusCode"],404)
        e=self.request(self.api.PREPARE,{"sha":"a"*40,"target":"production"})
        e["body"]='{"sha":"'+"a"*40+'","sha":"'+"a"*40+'","target":"production"}'
        self.assertEqual(self.handle(e)["statusCode"],400)

    def test_s3_conditional_create_replay_and_uncertain_write(self):
        import io
        a=self.api
        client=Mock()
        store=a.S3Requests(client)
        row=a.reservation(self.pins,self.sub,self.clock)
        raw=a._canonical(row)
        checksum=a._checksum(raw)
        client.put_object.return_value={"VersionId":"v1","ChecksumSHA256":checksum,
                                         "ServerSideEncryption":"AES256"}
        self.assertEqual(store.create(row),(row,True))
        call=client.put_object.call_args.kwargs
        self.assertEqual(call["IfNoneMatch"],"*")
        self.assertEqual(call["Key"],a.PREFIX+row["correlation_id"]+".json")
        class Precondition(Exception):
            response={"Error":{"Code":"PreconditionFailed"}}
        client.put_object.side_effect=Precondition()
        client.get_object.return_value={"VersionId":"v1","ChecksumSHA256":checksum,
              "ServerSideEncryption":"AES256","ContentType":"application/json",
              "ContentLength":len(raw),"Body":io.BytesIO(raw)}
        later=dict(row,created="2026-12-11T15:01:00+00:00")
        self.assertEqual(store.create(later),(row,False))
        self.assertTrue(client.get_object.return_value["Body"].closed)
        client.reset_mock()
        client.put_object.side_effect=TimeoutError("private error")
        with self.assertRaises(a.Unavailable):
            store.create(row)
        client.put_object.assert_called_once()
        client.get_object.assert_not_called()



class ReleaseRequestIntegrationTests(unittest.TestCase):
    def test_opt_in_roles_and_storage_guards(self):
        import release_request_api as api
        template=json.loads((ROOT/"infra/ops-control/template.json").read_text())
        storage=json.loads((ROOT/"infra/ops-control/storage-template.json").read_text())
        self.assertEqual(template["Parameters"]["EnableReleaseRequests"]["Default"],"false")
        self.assertEqual(template["Parameters"]["ReleaseOwnerSub"]["Default"],"")
        r=template["Resources"]
        for name in ("Operators","RequestRole","RequestFunction","RequestIntegration",
                     "PrepareReleaseRoute","CreateReleaseRequestRoute","ReadReleaseRequestRoute"):
            self.assertEqual(r[name]["Condition"],"UseReleaseRequests")
        for name,route in (("PrepareReleaseRoute",api.PREPARE),("CreateReleaseRequestRoute",api.CREATE),
                           ("ReadReleaseRequestRoute",api.READ)):
            props=r[name]["Properties"]
            self.assertEqual(props["RouteKey"],route)
            self.assertEqual(props["AuthorizationType"],"JWT")
            self.assertEqual(props["AuthorizationScopes"],[api.SCOPE])
        role=r["RequestRole"]["Properties"]
        self.assertEqual(role["RoleName"],api.WRITER_ROLE)
        statements=role["Policies"][0]["PolicyDocument"]["Statement"]
        actions={a for s in statements for a in s["Action"]}
        self.assertEqual(actions,{"logs:CreateLogStream","logs:PutLogEvents","secretsmanager:GetSecretValue",
                                  "s3:GetBucketPolicy","s3:GetObject","s3:PutObject"})
        write=next(s for s in statements if s["Action"]==["s3:PutObject"])
        self.assertEqual(write["Resource"],"arn:aws:s3:::"+api.BUCKET+"/"+api.PREFIX+"*.json")
        self.assertEqual(write["Condition"]["StringEquals"]["s3:if-none-match"],"*")
        self.assertIn("release_request_api.py",FILES)
        policy=storage["Resources"]["PackagePolicy"]["Properties"]["PolicyDocument"]
        client=Mock()
        client.get_bucket_policy.return_value={"Policy":json.dumps(policy)}
        self.assertTrue(api.verify_storage_guards(client))
        for guard in api.required_storage_guards():
            broken=dict(policy,Statement=[s for s in policy["Statement"] if s["Sid"]!=guard["Sid"]])
            client.get_bucket_policy.return_value={"Policy":json.dumps(broken)}
            self.assertFalse(api.verify_storage_guards(client))

    def test_dispatch_storage_guards_are_deny_only_and_isolated(self):
        import release_request_api as api
        storage=json.loads((ROOT/"infra/ops-control/storage-template.json").read_text())
        statements=storage["Resources"]["PackagePolicy"]["Properties"]["PolicyDocument"]["Statement"]
        prefix="arn:aws:s3:::"+api.BUCKET+"/observability/releases/production/"
        history=prefix+"dispatch-history/*"
        latch=prefix+"dispatch-latch.json"
        closeout=prefix+"dispatch-closeout/*"
        receipts=prefix+"receipts/*"
        ledger="arn:aws:s3:::"+api.BUCKET+"/observability/releases/ledger.jsonl"
        both=[history,latch]
        role="arn:aws:iam::"+api.ACCOUNT+":role/BakataControlProductionDispatcher"
        closeout_role="arn:aws:iam::"+api.ACCOUNT+":role/BakataControlProductionCloseout"
        publisher_role="arn:aws:iam::"+api.ACCOUNT+":role/bakata-control-receipt-publisher"
        executor="arn:aws:iam::"+api.ACCOUNT+":role/BakataHostAgentExecutor"
        approval="arn:aws:iam::"+api.ACCOUNT+":role/BakataControlHostPullApproval"
        host="arn:aws:s3:::"+api.BUCKET+"/observability/host-agent/bakata-prod-4gb"
        claims=host+"/claims/*"
        host_receipts=host+"/receipts/*"
        slot=host+"/slot.json"
        artifacts=host+"/artifacts/*"
        approvals=host+"/approvals/*"
        expected=[
            ("DenyForeignDispatchWriter","s3:PutObject",history,{"ArnNotEquals":{"aws:PrincipalArn":role}}),
            ("DenyForeignDispatchLatchWriter","s3:PutObject",latch,{"ArnNotEquals":{"aws:PrincipalArn":[role,executor]}}),
            ("DenyExecutorLatchWithoutInstallPurpose","s3:PutObject",latch,{"ArnEquals":{"aws:PrincipalArn":executor},"StringNotEqualsIfExists":{"aws:PrincipalTag/bakata:purpose":"release-install-latch"}}),
            ("DenyExecutorLatchWithoutStageService","s3:PutObject",latch,{"ArnEquals":{"aws:PrincipalArn":executor},"StringNotEqualsIfExists":{"aws:PrincipalTag/bakata:service":"stage"}}),
            ("DenyExecutorLatchWithoutPinnedHost","s3:PutObject",latch,{"ArnEquals":{"aws:PrincipalArn":executor},"StringNotEqualsIfExists":{"aws:PrincipalTag/bakata:host":"bakata-prod-4gb"}}),
            ("DenyExecutorLatchWithoutMatch","s3:PutObject",latch,{"ArnEquals":{"aws:PrincipalArn":executor},"Null":{"s3:if-match":"true"}}),
            ("DenyPullSlotWriterLatchWrite","s3:PutObject",latch,{"StringEquals":{"aws:PrincipalTag/bakata:purpose":"release-pull-slot-writer"}}),
            ("DenyNonConditionalDispatchHistoryWrite","s3:PutObject",history,{"StringNotEqualsIfExists":{"s3:if-none-match":"*"}}),
            ("DenyUnconditionalDispatchLatchWrite","s3:PutObject",latch,{"Null":{"s3:if-match":"true","s3:if-none-match":"true"}}),
            ("DenyInvalidDispatchLatchCreate","s3:PutObject",latch,{"Null":{"s3:if-none-match":"false"},"StringNotEquals":{"s3:if-none-match":"*"}}),
            ("DenyWildcardDispatchLatchMatch","s3:PutObject",latch,{"StringEquals":{"s3:if-match":"*"}}),
            ("DenyDualDispatchLatchConditions","s3:PutObject",latch,{"Null":{"s3:if-match":"false","s3:if-none-match":"false"}}),
            ("DenyUnencryptedDispatchWrite","s3:PutObject",both,{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyDispatchDeletion",["s3:DeleteObject","s3:DeleteObjectVersion"],both,None),
            ("DenyForeignCloseoutWriter","s3:PutObject",closeout,{"ArnNotEquals":{"aws:PrincipalArn":closeout_role}}),
            ("DenyNonConditionalCloseoutWrite","s3:PutObject",closeout,{"StringNotEqualsIfExists":{"s3:if-none-match":"*"}}),
            ("DenyUnencryptedCloseoutWrite","s3:PutObject",closeout,{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyCloseoutDeletion",["s3:DeleteObject","s3:DeleteObjectVersion"],closeout,None),
            ("DenyForeignReceiptWriter","s3:PutObject",receipts,{"ArnNotEquals":{"aws:PrincipalArn":publisher_role}}),
            ("DenyNonConditionalReceiptWrite","s3:PutObject",receipts,{"StringNotEqualsIfExists":{"s3:if-none-match":"*"}}),
            ("DenyUnencryptedReceiptWrite","s3:PutObject",receipts,{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyReceiptDeletion",["s3:DeleteObject","s3:DeleteObjectVersion"],receipts,None),
            ("DenyForeignLedgerWriter","s3:PutObject",ledger,{"ArnNotEquals":{"aws:PrincipalArn":closeout_role}}),
            ("DenyUnencryptedLedgerWrite","s3:PutObject",ledger,{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyForeignHostAgentWriter","s3:PutObject",[claims,host_receipts],{"ArnNotEquals":{"aws:PrincipalArn":executor}}),
            ("DenyNonConditionalHostAgentWrite","s3:PutObject",[claims,host_receipts],{"StringNotEqualsIfExists":{"s3:if-none-match":"*"}}),
            ("DenyUnencryptedHostAgentWrite","s3:PutObject",[claims,host_receipts],{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyHostAgentDeletion",["s3:DeleteObject","s3:DeleteObjectVersion"],host+"/*",None),
            ("DenyHostAgentSlotOverwrite","s3:PutObject",slot,{"ArnNotEquals":{"aws:PrincipalArn":role}}),
            ("DenyForeignHostAgentArtifactWriter","s3:PutObject",artifacts,{"ArnNotEquals":{"aws:PrincipalArn":role}}),
            ("DenyHostPullProjectionWithoutWriterPurpose","s3:PutObject",[slot,artifacts],{"StringNotEqualsIfExists":{"aws:PrincipalTag/bakata:purpose":"release-pull-slot-writer"}}),
            ("DenyUnconditionalHostPullSlotWrite","s3:PutObject",slot,{"Null":{"s3:if-match":"true","s3:if-none-match":"true"}}),
            ("DenyWildcardHostPullSlotMatch","s3:PutObject",slot,{"StringEquals":{"s3:if-match":"*"}}),
            ("DenyInvalidHostPullSlotCreate","s3:PutObject",slot,{"Null":{"s3:if-none-match":"false"},"StringNotEquals":{"s3:if-none-match":"*"}}),
            ("DenyDualHostPullSlotConditions","s3:PutObject",slot,{"Null":{"s3:if-match":"false","s3:if-none-match":"false"}}),
            ("DenyForeignHostPullApprovalWriter","s3:PutObject",approvals,{"ArnNotEquals":{"aws:PrincipalArn":approval}}),
            ("DenyNonConditionalHostPullInputWrite","s3:PutObject",[approvals,artifacts],{"StringNotEqualsIfExists":{"s3:if-none-match":"*"}}),
            ("DenyUnencryptedHostPullProjectionWrite","s3:PutObject",[approvals,artifacts,slot],{"StringNotEqualsIfExists":{"s3:x-amz-server-side-encryption":"AES256"}}),
            ("DenyUnconditionalLedgerWrite","s3:PutObject",ledger,{"Null":{"s3:if-match":"true","s3:if-none-match":"true"}}),
            ("DenyWildcardLedgerMatch","s3:PutObject",ledger,{"StringEquals":{"s3:if-match":"*"}}),
            ("DenyDualLedgerConditions","s3:PutObject",ledger,{"Null":{"s3:if-match":"false","s3:if-none-match":"false"}}),
            ("DenyInvalidLedgerCreate","s3:PutObject",ledger,{"Null":{"s3:if-none-match":"false"},"StringNotEquals":{"s3:if-none-match":"*"}}),
            ("DenyLedgerDeletion",["s3:DeleteObject","s3:DeleteObjectVersion"],ledger,None),
        ]
        guards=[]
        for sid,action,resource,condition in expected:
            row=dict(Sid=sid,Effect="Deny",Principal="*",Action=action,Resource=resource)
            if condition is not None:
                row["Condition"]=condition
            guards.append(row)
        self.assertEqual(statements[4:],guards)
        self.assertEqual(statements[1:4],api.required_storage_guards())
        self.assertTrue(all(s["Effect"]=="Deny" for s in statements))
        bucket=storage["Resources"]["PackageBucket"]["Properties"]
        self.assertEqual(bucket["VersioningConfiguration"],{"Status":"Enabled"})
        rules=bucket["LifecycleConfiguration"]["Fn::If"][1]["Rules"]
        for rule in rules:
            self.assertFalse(any(key.startswith(rule["Prefix"]) for key in
                     ("observability/releases/production/dispatch-latch.json",
                      "observability/releases/production/dispatch-history/"+("a"*64)+".json",
                      "observability/releases/production/dispatch-closeout/"+("a"*64)+".json",
                      "observability/releases/production/receipts/"+("a"*64)+".json")))
        self.assertEqual(set(storage["Resources"]),{"PackageBucket","PackagePolicy"})

    def test_dual_membership_owner_and_disabled_handler(self):
        import release_request_api as api
        owner="12345678-1234-1234-1234-123456789abc"
        e=event(**{"sub":owner,"scope":"openid bakata-control/read bakata-control/release-request",
                   "cognito:groups":"[bakata-control-readers, bakata-control-operators]"})
        with patch.dict(os.environ,dict(ENV,RELEASE_REQUESTS_ENABLED="true",RELEASE_OWNER_SUB=owner),clear=True):
            self.assertTrue(portal.authorized(e))
            self.assertEqual(portal.release_operator(e),owner)
            wrong=event(**{"sub":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                 "scope":"bakata-control/release-request","cognito:groups":"[bakata-control-operators]"})
            wrong["routeKey"]=api.CREATE
            with patch.object(portal,"github_auth") as auth:
                self.assertEqual(portal.release_requests(wrong,None)["statusCode"],403)
                auth.assert_not_called()
        with patch.dict(os.environ,ENV,clear=True):
            self.assertIsNone(portal.release_operator(e))
            self.assertEqual(portal.release_requests(e,None)["statusCode"],403)
        self.assertFalse(api.groups_claim("[bakata-control-readers, unknown]"))


    def test_http_api_dual_group_claim_encodings(self):
        import release_request_api as api
        owner="12345678-1234-1234-1234-123456789abc"
        reader, operator=api.READER_GROUP,api.GROUP
        both={reader,operator}
        accepted=([reader,operator], [operator,reader],
                  json.dumps([reader,operator]), json.dumps([operator,reader]),
                  f"[{reader}, {operator}]", f"[{operator},{reader}]",
                  f"[{reader} {operator}]", f"[{operator} {reader}]")
        with patch.dict(os.environ,dict(ENV,RELEASE_REQUESTS_ENABLED="true",RELEASE_OWNER_SUB=owner),clear=True):
            for claim in accepted:
                with self.subTest(claim=claim):
                    self.assertEqual(api.groups_claim(claim),both)
                    e=event(**{"sub":owner,"scope":"openid bakata-control/read bakata-control/release-request",
                               "cognito:groups":claim})
                    self.assertTrue(portal.authorized(e))
                    self.assertEqual(portal.release_operator(e),owner)
                    for change in ({"sub":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
                                   {"token_use":"id"},{"scope":"bakata-control/read"},
                                   {"iss":"other"},{"client_id":"other"}):
                        bad=event(**(dict(e["requestContext"]["authorizer"]["jwt"]["claims"],**change)))
                        self.assertIsNone(portal.release_operator(bad))
            for claim in (f"[{reader} {operator}-other]", f"[{reader} unknown]",
                          f"[{reader} {reader}]", f"[{operator} {operator}]",
                          f"[{reader} {operator} unknown]", f"[{reader}  {operator}]",
                          f"[{reader}\t{operator}]", f"{reader} {operator}",
                          f"[{reader}, {operator} unknown]", [reader, 1], [],
                          {"group":operator}, None):
                with self.subTest(rejected=claim):
                    self.assertFalse(api.groups_claim(claim))
                    e=event(**{"sub":owner,"scope":"openid bakata-control/read bakata-control/release-request",
                               "cognito:groups":claim})
                    self.assertFalse(portal.authorized(e))
                    self.assertIsNone(portal.release_operator(e))
            reader_only=event(**{"sub":owner,"scope":"openid bakata-control/read bakata-control/release-request",
                                 "cognito:groups":f"[{reader}]"})
            self.assertTrue(portal.authorized(reader_only))
            self.assertIsNone(portal.release_operator(reader_only))

if __name__=="__main__":
    unittest.main()
