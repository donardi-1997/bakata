import unittest
import datetime as dt
from unittest.mock import patch
import bakata_ops_dashboard as ops

def instance(name, tag="development"):
    return {"name": name, "tags": [{"key":"Project","value":"bakata"},{"key":"Environment","value":tag}],
            "location":{"regionName":"us-east-1"}, "state":{"name":"running"}, "isStaticIp":True}

class ControlTests(unittest.TestCase):
    def test_production_and_unprovisioned_test(self):
        result = ops.select_instances([instance("bakata-prod-4gb")])
        self.assertEqual(set(result), {"production","qa"})
        self.assertEqual(result["production"]["actual"], "bakata-prod-4gb")
        self.assertEqual(result["qa"]["state"], "not-provisioned")
        self.assertIsNone(result["qa"]["actual"])
        self.assertIsNone(result["qa"]["tag"])
    def test_deleted_legacy_name_is_not_production(self):
        # bakata-dev-2gb was deleted by the owner; the historical name must not
        # shadow or ambiguate the surviving production instance.
        result = ops.select_instances([instance("bakata-dev-2gb"), instance("bakata-prod-4gb")])
        self.assertEqual(result["production"]["actual"], "bakata-prod-4gb")
        self.assertIsNone(ops.select_instances([instance("bakata-dev-2gb")])["production"]["actual"])
    def test_ambiguity_fails_closed(self):
        result = ops.select_instances([instance("bakata-prod-4gb"), instance("bakata-prod-4gb")])
        self.assertEqual(result["production"]["state"],"unknown")
        self.assertIsNone(result["production"]["actual"])
    def test_account_guard(self):
        with patch.object(ops,"aws",return_value={"Account":"000000000000"}) as aws, patch.object(ops,"github",side_effect=RuntimeError):
            data=ops.collect("bakata","111111111111")
        self.assertFalse(data["sources"]["aws"])
        self.assertEqual(aws.call_count,1)
    def test_classification(self):
        row={"id":1,"path":".github/workflows/qa-deploy.yml","conclusion":"success","head_sha":"a"*40}
        self.assertEqual(ops.run_summary(row)["kind"],"BQI · no Lightsail")
        self.assertIsNone(ops.deployment_summary({"environment":"bqi-qa-deploy","sha":"a"*40},[]))
        self.assertEqual(ops.deployment_summary({"environment":"production","sha":"a"*40},[])["state"],"unknown")
    def test_escape_and_no_fabricated_runtime(self):
        data={"instances":ops.select_instances([instance("bakata-prod-4gb")]),"runs":[ops.run_summary({"id":7,"name":"<script>alert(1)</script>","head_sha":"a"*40,"conclusion":"success"})]}
        page=ops.render(data)
        self.assertIn("&lt;script&gt;",page)
        self.assertNotIn("<script>",page)
        self.assertIn("Commit activo en servidor</dt><dd>Sin verificar",page)
        self.assertIn("bakata-prod-4gb",page)
        self.assertIn("No aprovisionado",page)
        self.assertNotIn("https://qa.bakata.store",page)
        self.assertNotIn("<form",page)
    def test_wrong_project(self):
        row=instance("bakata-prod-4gb"); row["tags"]=[]
        self.assertIsNone(ops.select_instances([row])["production"]["actual"])

    def test_host_binding(self):
        rows=[dict(instance("bakata-prod-4gb"),privateIpAddress="172.26.7.217")]
        managed=[{"InstanceId":"mi-"+"a"*17,"ComputerName":"ip-172-26-7-217.ec2.internal","PingStatus":"Online"}]
        self.assertEqual(ops.host_targets(rows,managed)["production"][1],"ip-172-26-7-217")
        self.assertEqual(ops.host_targets(rows,managed*2),{})
        self.assertEqual(ops.host_targets(rows,[dict(managed[0],PingStatus="ConnectionLost")]),{})
    def test_observation_and_expiry(self):
        raw="HOST ip-172-26-7-217\nHEAD "+"a"*40+"\nTRACKED_DIRTY 0\nRAM_KIB 100\nRAM_AVAILABLE_KIB 60\nDISK 100 85\nWP running healthy\nDB running healthy\nHTTP 200\n"
        result={"Status":"Success","ResponseCode":0,"StandardOutputContent":raw,"ExecutionEndDateTime":"2026-12-06T22:00:00Z"}
        o=ops.parse_observation(result,"ip-172-26-7-217","bakata-prod-4gb")
        self.assertEqual((o["ram_pct"],o["disk_pct"]),(40,15))
        now=dt.datetime(2026,12,6,22,5,tzinfo=dt.timezone.utc)
        self.assertTrue(ops.observation_fresh(o,"bakata-prod-4gb",now))
        self.assertFalse(ops.observation_fresh(o,"bakata-qa-2gb",now))
        self.assertFalse(ops.observation_fresh(o,"bakata-prod-4gb",now+dt.timedelta(minutes=20)))
        self.assertIsNone(ops.parse_observation(dict(result,StandardOutputContent=raw+"HTTP 200\n"),"ip-172-26-7-217","bakata-prod-4gb"))
        self.assertIsNone(ops.parse_observation(dict(result,StandardOutputContent=raw.replace("RAM_AVAILABLE_KIB 60","RAM_AVAILABLE_KIB 101")),"ip-172-26-7-217","bakata-prod-4gb"))
    def test_probe_is_fixed(self):
        self.assertIn("git status --porcelain --untracked-files=no",ops.probe_command("production","ip-172-26-7-217"))
        with self.assertRaises(ValueError):
            ops.probe_command("production","invalid;command")
        with self.assertRaisesRegex(ValueError,"target-not-provisioned"):
            ops.probe_command("qa","ip-172-26-4-126")
        with patch.object(ops,"aws",return_value={"Account":"000000000000"}) as aws:
            self.assertEqual(ops.observe_hosts("bakata","111111111111"),{})
            self.assertEqual(aws.call_count,1)

    def test_network_binding(self):
        instances=ops.select_instances([instance("bakata-prod-4gb"),instance("bakata-qa-2gb","qa")])
        # The static IP resource deliberately keeps its historical name.
        addresses=[{"name":"bakata-dev-ip","isAttached":True,"attachedTo":"bakata-prod-4gb","ipAddress":"203.0.113.10"},
                   {"name":"bakata-qa-ip","isAttached":True,"attachedTo":"bakata-qa-2gb"}]
        network=ops.network_summary(instances,addresses)
        self.assertEqual(network["production"]["state"],"verified")
        self.assertNotIn("203.0.113.10",str(network))
        self.assertEqual(ops.network_summary(instances,addresses+[dict(addresses[0],name="bakata-prod-ip")])["production"]["state"],"ambiguous")
        self.assertEqual(ops.network_summary(instances,[dict(addresses[0],attachedTo="bakata-qa-2gb")])["production"]["state"],"ambiguous")

    def test_migration_never_authorizes(self):
        instances=ops.select_instances([instance("bakata-prod-4gb","production")])
        network=ops.network_summary(instances,[{"name":"bakata-prod-ip","isAttached":True,"attachedTo":"bakata-prod-4gb"}])
        data={"instances":instances,"network":network,"sources":{"aws":True},"instance_count":1,"snapshots":{"production":{"count":10}}}
        plan=ops.migration_assessment(data)
        self.assertEqual(plan["status"],"plan-only")
        self.assertEqual(sum(r["state"]=="verified" for r in plan["checks"]),4)
        self.assertEqual(sum(r["state"]=="pending" for r in plan["checks"]),4)
        self.assertEqual(sum(r["state"]=="not-provisioned" for r in plan["checks"]),1)
        self.assertEqual(ops.migration_assessment(dict(data,instance_count=3))["checks"][0]["state"],"blocked")
        self.assertEqual(ops.migration_assessment({})["checks"][0]["state"],"unknown")
        page=ops.render(data)
        self.assertIn("Normalización de infraestructura",page)
        self.assertIn("Restauración independiente",page)
        self.assertNotIn("<form",page)

    def test_release_history_distinguishes_source_from_runner(self):
        from bakata_ops_release_history import summarize, PLAN, PUBLISH, REPO
        run={"id":91,"run_attempt":2,"repository":{"full_name":REPO},"path":PLAN,
             "head_branch":"main","event":"workflow_dispatch","head_sha":"b"*40,
             "display_title":"BCO plan production "+"a"*40,"status":"completed","conclusion":"success"}
        artifact={"name":"ops-release-plan-91-2","id":12,"expired":False}
        row=summarize(run,PLAN,[artifact])
        self.assertEqual(row["candidate_sha"],"a"*40)
        self.assertEqual(row["artifact_state"],"listed")
        self.assertEqual(row["target"],"production")
        self.assertEqual(summarize(run,PLAN,[dict(artifact,name="ops-release-plan-91-1")])["artifact_state"],"missing")
        self.assertEqual(summarize(run,PLAN,[dict(artifact,expired=True)])["artifact_state"],"expired")
        self.assertIsNone(summarize(dict(run,event="pull_request"),PLAN))
        self.assertIsNone(summarize(dict(run,repository={"full_name":"other/repo"}),PLAN))
        self.assertIsNone(summarize(dict(run,display_title="invalid"),PLAN))
        publication=summarize(dict(run,path=PUBLISH,display_title="BPR release artifact "+"a"*40),PUBLISH)
        self.assertIsNone(publication["target"])
        page=ops.render({"release_history":[row,publication]})
        self.assertIn("Preparación de releases",page)
        self.assertIn("Artefacto listado no significa",page)
        self.assertIn("/actions/runs/91/artifacts/12",page)
        self.assertNotIn("<form",page)

    def test_release_journal_conservative(self):
        from bakata_ops_journal import parse_fields, assess
        good={"RELEASE_JOURNAL":"no-active-marker","LAST_SUCCESS":"a"*40}
        self.assertEqual(parse_fields(good,True)["last_success"],"a"*40)
        self.assertIsNone(parse_fields(good,False))
        self.assertIsNone(parse_fields(dict(good,LAST_SUCCESS="malformed"),True))
        self.assertIsNone(parse_fields(dict(good,RELEASE_JOURNAL="unavailable"),True))
        obs=dict(parse_fields(good,True),sha="a"*40,dirty=0)
        self.assertEqual(assess(obs,True)[0],"match")
        self.assertEqual(assess(obs,False)[0],"unknown")
        self.assertEqual(assess(dict(obs,sha="b"*40),True)[0],"blocked")
        self.assertEqual(assess(dict(obs,dirty=1),True)[0],"blocked")
        self.assertEqual(assess(dict(obs,journal="reconciliation-required"),True)[0],"blocked")
        self.assertIn("bakata-production-release",ops.probe_command("production","ip-172-26-7-217"))
        with self.assertRaisesRegex(ValueError,"target-not-provisioned"):
            ops.probe_command("qa","ip-172-26-4-126")

    def test_attempt_scoped_job_metadata(self):
        from bakata_ops_release_history import collect_job_summaries
        job={"id":41,"run_id":9,"run_attempt":2,"name":"<script>job</script>","conclusion":"failure",
             "steps":[{"name":"<script>step</script>","conclusion":"failure"}]}
        with patch.object(ops,"github",return_value={"total_count":2,"jobs":[job,dict(job,id=42,run_attempt=1)]}) as gh:
            rows=collect_job_summaries(gh,[{"run_id":9,"attempt":2}])
            gh.assert_called_once_with("actions/runs/9/attempts/2/jobs?per_page=30")
        self.assertEqual(len(rows),1)
        page=ops.render({"release_jobs":rows})
        self.assertIn("/actions/runs/9/job/41",page)
        self.assertIn("&lt;script&gt;step",page)
        self.assertNotIn("<script>",page)

if __name__ == "__main__":
    unittest.main()
