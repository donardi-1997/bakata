"""Static readiness inventory. Passing this audit NEVER authorizes a pilot."""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
TEMPLATES={
    "foundation.json": {"EnableFixtureNetwork","EnableFixturePersistence","EnableProxyFixture",
                        "EnableWorkerPackageBinding"},
    "proxy-task.json":{"EnableProxyRepository","EnableProxyTask"},
    "pair-controller.json":{"EnablePairController","EnablePairLaunch"},
    "watchdog.json":{"EnableWatchdog"},
}
BLOCKERS={
    "authorization":"No explicit authorization for real supplier queries or infrastructure activation.",
    "credential_delivery":"Per-run mTLS and supplier credential delivery, revocation and cleanup not verified on target infrastructure.",
    "target_isolation":"No runtime target-environment verification of IAM, KMS, endpoint policies, routes or independent termination.",
    "worker_scope":"Integrated WordPress worker is a fixed two-page synthetic fixture, not a live pilot runner.",
    "census_integration":"Multi-window census has not been connected to the integrated worker.",
    "catalog_contract":"Provider ordering, pagination consistency, rate limits and permitted scope have not been verified.",
    "recovery":"Recovery of saved evidence tested locally; target-side interrupted/ambiguous calls and host failures remain unvalidated.",
    "retention":"Compact copy not automatically promoted; storage headroom and retention ownership need operational review.",
}
def inspect(root=ROOT):
    errors=[]
    checks=[]
    for name,flags in TEMPLATES.items():
        obj=json.loads((root/"infra"/"research-aws"/name).read_text())
        parameters=obj["Parameters"]
        actual={k for k in parameters if k.startswith("Enable")}
        if actual!=flags:
            errors.append(name+": unexpected enable-flag inventory")
        for flag in sorted(flags|actual):
            p=parameters.get(flag,{})
            ok=p.get("Default")=="false" and set(p.get("AllowedValues",[]))=={"true","false"}
            checks.append({"template":name,"flag":flag,"disabled_by_default":ok})
            if not ok: errors.append(name+":"+flag+": expected explicit disabled default")
        # No service or public function URL should silently create a live runner.
        for key,value in obj["Resources"].items():
            if value["Type"] in {"AWS::ECS::Service","AWS::Lambda::Url","AWS::Scheduler::Schedule"}:
                errors.append(name+":"+key+": unexpected autonomous/public resource")
    return {"schema":"bakata-research-pilot-readiness-v1",
        "decision":"NO-GO","live_authorized":False,"provider_queries":0,
        "scope":"static-repository-only","static_checks":checks,
        "static_errors":errors,"blockers":BLOCKERS,
        "note":"Passing static checks is not proof of deployed configuration, credential safety or live authorization."}

if __name__=="__main__":
    result=inspect()
    print(json.dumps(result,sort_keys=True,indent=2))
    sys.exit(1 if result["static_errors"] else 0)
