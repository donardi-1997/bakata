import copy
import unittest

from intelligence.research_fixture_credential_policy import ACCOUNT,REGION,SERVICE,build_candidate,validate_candidate
from intelligence.research_mtls_package import SCHEMA
from test_research_local_census import NOW


def fixture(role):
    run="fixture-policy"
    d=dict(schema=SCHEMA,run=run,role=role,until=NOW+300,ca_sha256="a"*64,
           leaf_sha256=("b" if role=="proxy" else "c")*64,
           peer="c"*64 if role=="proxy" else "proxy."+run+".invalid")
    return {"binding":{"descriptor":d,"secret_id":"fixture-secret/"+run+"/"+role,
                      "version":("1" if role=="proxy" else "2")*32},
            "secret_arn":f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:bakata/research/fixture/{run}/{role}-abc123",
            "key_arn":f"arn:aws:kms:{REGION}:{ACCOUNT}:key/00000000-0000-0000-0000-"+("1" if role=="proxy" else "2")*12,
            "execution_role_arn":f"arn:aws:iam::{ACCOUNT}:role/bk-{run}-{role}-exec"}


def matches(statement,action,resource,context):
    """Tiny literal subset test, NOT IAM authorization simulation."""
    if statement["Effect"]!="Allow" or (action,resource)!=(statement["Action"],statement["Resource"]):
        return False
    c=statement["Condition"]
    return all(context.get(k)==v for k,v in c["StringEquals"].items()) and (
        isinstance(context.get("aws:CurrentTime"),str)
        and context["aws:CurrentTime"]<c["DateLessThan"]["aws:CurrentTime"])


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.p,self.w=fixture("proxy"),fixture("worker")
        self.c=build_candidate(self.p,self.w,now=NOW)

    def test_exact_resource_and_action_inventory(self):
        self.assertEqual(self.c["decision"],"NO-GO")
        self.assertFalse(self.c["ecs_native_injection_compatible"])
        for role,b in (("proxy",self.p),("worker",self.w)):
            f=self.c[role]
            sm,kms=f["credential_identity_policy"]["Statement"]
            self.assertEqual((sm["Action"],sm["Resource"]),("secretsmanager:GetSecretValue",b["secret_arn"]))
            self.assertEqual((kms["Action"],kms["Resource"]),("kms:Decrypt",b["key_arn"]))
            self.assertEqual(f["key_policy_fragment"]["Principal"],{"AWS":b["execution_role_arn"]})
            self.assertEqual(f["key_policy_fragment"]["Condition"],kms["Condition"])
            self.assertEqual(f["trust"]["Statement"][0]["Principal"],{"Service":"ecs-tasks.amazonaws.com"})
        self.assertTrue(validate_candidate(self.c,self.p,self.w,now=NOW)["exact_fragments"])

    def test_cross_role_version_stage_missing_and_deadline(self):
        sm,kms=self.c["proxy"]["credential_identity_policy"]["Statement"]
        context=dict(sm["Condition"]["StringEquals"],**{"aws:CurrentTime":"2020-01-01T00:00:00Z"})
        self.assertTrue(matches(sm,"secretsmanager:GetSecretValue",self.p["secret_arn"],context))
        for action,resource,ctx in (
            ("secretsmanager:GetSecretValue",self.w["secret_arn"],context),
            ("secretsmanager:ListSecrets",self.p["secret_arn"],context),
            ("secretsmanager:PutSecretValue",self.p["secret_arn"],context),
            ("secretsmanager:GetSecretValue",self.p["secret_arn"],dict(context,**{"secretsmanager:VersionId":self.w["binding"]["version"]})),
            ("secretsmanager:GetSecretValue",self.p["secret_arn"],dict(context,**{"secretsmanager:VersionStage":"AWSPREVIOUS"})),
            ("secretsmanager:GetSecretValue",self.p["secret_arn"],{k:v for k,v in context.items() if k!="secretsmanager:VersionStage"}),
            ("secretsmanager:GetSecretValue",self.p["secret_arn"],dict(context,**{"aws:CurrentTime":sm["Condition"]["DateLessThan"]["aws:CurrentTime"]})),
        ):
            self.assertFalse(matches(sm,action,resource,ctx))

    def test_decrypt_service_context_and_key(self):
        _,kms=self.c["proxy"]["credential_identity_policy"]["Statement"]
        context=dict(kms["Condition"]["StringEquals"],**{"aws:CurrentTime":"2020-01-01T00:00:00Z"})
        self.assertTrue(matches(kms,"kms:Decrypt",self.p["key_arn"],context))
        self.assertFalse(matches(kms,"kms:Decrypt",self.w["key_arn"],context))
        self.assertFalse(matches(kms,"kms:GenerateDataKey",self.p["key_arn"],context))
        for k in kms["Condition"]["StringEquals"]:
            self.assertFalse(matches(kms,"kms:Decrypt",self.p["key_arn"],{a:b for a,b in context.items() if a!=k}))
            self.assertFalse(matches(kms,"kms:Decrypt",self.p["key_arn"],dict(context,**{k:"wrong"})))

    def test_reject_scope_and_resource_substitution(self):
        for change in (
            {"secret_arn":self.w["secret_arn"]},
            {"secret_arn":self.p["secret_arn"].replace(ACCOUNT,"999999999999")},
            {"secret_arn":self.p["secret_arn"][:-6]+"*"},
            {"key_arn":"arn:aws:kms:us-east-1:"+ACCOUNT+":alias/fixture"},
            {"execution_role_arn":self.w["execution_role_arn"]},
            {"key_arn":self.w["key_arn"]},
        ):
            with self.assertRaises(ValueError): build_candidate(dict(self.p,**change),self.w,now=NOW)
        with self.assertRaises(ValueError): build_candidate(self.p,self.w,now=NOW+300)

    def test_drift_mutations(self):
        changes=[
            (("proxy","credential_identity_policy","Statement",0,"Resource"),"*"),
            (("proxy","credential_identity_policy","Statement",0,"Action"),"secretsmanager:*"),
            (("proxy","credential_identity_policy","Statement",0,"Condition"),{}),
            (("proxy","credential_identity_policy","Statement",1,"Resource"),"*"),
            (("proxy","credential_identity_policy","Statement",1,"Condition","StringEquals","kms:ViaService"),""),
            (("proxy","key_policy_fragment","Principal"),{"AWS":"*"}),
            (("worker","trust","Statement",0,"Condition"),{}),
            (("decision",),"GO"),(("live_authorized",),True),
            (("ecs_native_injection_compatible",),True)
        ]
        for path,value in changes:
            bad=copy.deepcopy(self.c)
            node=bad
            for part in path[:-1]: node=node[part]
            node[path[-1]]=value
            with self.assertRaises(ValueError): validate_candidate(bad,self.p,self.w,now=NOW)


if __name__=="__main__": unittest.main()
