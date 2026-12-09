import importlib.util
import json
import pathlib
import unittest

spec=importlib.util.spec_from_file_location("broker",pathlib.Path(__file__).with_name("research_dropi_credential_broker.py"))
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ACCOUNT="123456789012"
ARN="arn:aws:secretsmanager:us-east-1:"+ACCOUNT+":secret:"+m.NAME+"-AbCd12"
VERSION="a"*32

class Missing(Exception):
    response={"Error":{"Code":"ResourceNotFoundException"}}

class Fake:
    def __init__(self):self.meta=None;self.calls=[]
    def describe_secret(self,**kw):
        self.calls.append(("describe",kw))
        if self.meta is None:raise Missing()
        return self.meta
    def create_secret(self,**kw):
        self.calls.append(("create",kw))
        self.meta={"ARN":ARN,"Name":m.NAME,"Description":kw["Description"],"VersionIdsToStages":{kw["ClientRequestToken"]:["AWSCURRENT"]}}
        return {"ARN":ARN,"Name":m.NAME,"VersionId":kw["ClientRequestToken"]}
    def put_secret_value(self,**kw):
        self.calls.append(("put",kw))
        self.meta["VersionIdsToStages"]={kw["ClientRequestToken"]:["AWSCURRENT"]}
        return {"ARN":ARN,"Name":m.NAME,"VersionId":kw["ClientRequestToken"]}

def req(op="save",store="bakata.store",**kw):
    d={"schema":m.REQUEST,"op":op,"store_name":store}
    if op=="save":d.update(token="synthetic-credential",replace=False,request_id=VERSION)
    d.update(kw)
    return m.decode(json.dumps(d).encode()+b"\n")

class Tests(unittest.TestCase):
    def setUp(self):
        self.client=Fake();self.b=m.Broker(self.client,ACCOUNT)
    def test_exact_writer_identity(self):
        good={"Account":ACCOUNT,"Arn":"arn:aws:sts::"+ACCOUNT+":assumed-role/BakataIntelligenceDropiCredentialWriter/broker-session"}
        m.validate_writer_identity(good,ACCOUNT)
        for identity in ({**good,"Account":"000000000000"},
                         {**good,"Arn":good["Arn"].replace("BakataIntelligenceDropiCredentialWriter","Admin")},
                         {**good,"Arn":"arn:aws:iam::"+ACCOUNT+":user/writer"},{}):
            with self.assertRaises(ValueError):m.validate_writer_identity(identity,ACCOUNT)
        candidate = dict(good, Arn="arn:aws:sts::"+ACCOUNT+":assumed-role/BakataCandidateDropiCredentialWriter/broker-session")
        with self.assertRaises(ValueError):
            m.validate_writer_identity(candidate, ACCOUNT)
        m.validate_writer_identity(candidate, ACCOUNT, m.CANDIDATE_WRITER_ROLE)
        with self.assertRaises(ValueError):
            m.validate_writer_identity(candidate, ACCOUNT, "UnapprovedRole")

    def test_create_status_replace(self):
        self.assertEqual(self.b.execute(req("status")),"missing")
        self.assertEqual(self.b.execute(req()),"saved")
        self.assertEqual(self.b.execute(req("status")),"configured")
        self.assertEqual(self.b.execute(req()),"exists")
        self.assertEqual(self.b.execute(req(store="other.store",replace=True)),"store-mismatch")
        self.assertEqual(self.b.execute(req(replace=True,request_id="b"*32)),"saved")
        writes=[(op,v) for op,v in self.client.calls if op!="describe"]
        self.assertEqual([op for op,v in writes],["create","put"])
        self.assertEqual(json.loads(writes[0][1]["SecretString"]),{"schema":"bakata-dropify-research-secret-v1","store_id":"1","token":"synthetic-credential"})
        self.assertEqual(writes[1][1]["SecretId"],ARN)
        self.assertEqual(writes[1][1]["VersionStages"],["AWSCURRENT"])
    def test_scope(self):
        for changes in ({"store":""},{"store":"../other"},{"store":" leading"},{"store":"a"*65},{"token":"two words"},{"token":"x"*1001},{"replace":1},{"request_id":"x"},{"extra":"secret"}):
            with self.assertRaises(ValueError):req(**changes)
        with self.assertRaises(ValueError):req("status",token="x")
        with self.assertRaises(ValueError):m.decode(b'{"schema":"x","schema":"y"}\n')
        self.assertEqual(self.b.execute(req(replace=True)),"missing")
    def test_wrong_metadata(self):
        self.b.execute(req())
        self.client.meta["RotationEnabled"]=True
        self.assertEqual(self.b.execute(req(replace=True)),"uncertain")
        self.client.meta["RotationEnabled"]=False
        self.client.meta["ARN"]=ARN.replace(ACCOUNT,"000000000000")
        self.assertEqual(self.b.execute(req("status")),"uncertain")
        self.assertEqual(len([x for x in self.client.calls if x[0]=="create"]),1)
    def test_ambiguous_create_no_retry(self):
        def fail(**kw):raise RuntimeError("synthetic-token")
        self.client.create_secret=fail
        self.assertEqual(self.b.execute(req()),"uncertain")

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.arn="arn:aws:secretsmanager:us-east-1:"+ACCOUNT+":secret:"+m.CANDIDATE_NAME+"-AbCd12"
        self.client=Fake()
        self.client.meta={"ARN":self.arn,"Name":m.CANDIDATE_NAME,
                          "Description":"Bakata Intelligence store 1 name bakata.store",
                          "Tags":[{"Key":"environment","Value":"candidate"}],
                          "VersionIdsToStages":{}}
        self.b=m.Broker(self.client,ACCOUNT,m.CANDIDATE_WRITER_ROLE)

    def test_preprovisioned_empty_resource_and_first_version(self):
        self.assertEqual(self.b.execute(req("status")),"missing")
        self.assertEqual(self.b.execute(req(replace=True)),"missing")
        def put(**kw):
            self.client.calls.append(("put",kw))
            self.client.meta["VersionIdsToStages"]={kw["ClientRequestToken"]:["AWSCURRENT"]}
            return {"ARN":self.arn,"Name":m.CANDIDATE_NAME,"VersionId":kw["ClientRequestToken"]}
        self.client.put_secret_value=put
        self.assertEqual(self.b.execute(req()),"saved")
        self.assertEqual(self.b.execute(req("status")),"configured")
        self.assertEqual(self.b.execute(req()),"exists")
        self.assertEqual(self.b.execute(req(replace=True,request_id="b"*32)),"saved")
        self.assertEqual([kw["SecretId"] for op,kw in self.client.calls if op=="put"],[self.arn,self.arn])
        self.assertTrue(all(kw["SecretId"]==m.CANDIDATE_NAME for op,kw in self.client.calls if op=="describe"))
        self.assertFalse(any(op=="create" for op,kw in self.client.calls))

    def test_absent_resource_never_created(self):
        self.client.meta=None
        self.assertEqual(self.b.execute(req("status")),"uncertain")
        self.assertEqual(self.b.execute(req()),"uncertain")
        self.assertTrue(all(op=="describe" for op,kw in self.client.calls))

    def test_production_resource_and_wrong_tags_fail_closed(self):
        base=dict(self.client.meta)
        for meta in ({**base,"ARN":ARN,"Name":m.NAME},
                     {**base,"Tags":[]},
                     {**base,"Tags":[{"Key":"environment","Value":"production"}]},
                     {**base,"VersionIdsToStages":{"a"*32:["AWSPENDING"]}}):
            self.client.meta=meta
            self.assertEqual(self.b.execute(req()),"uncertain")
        self.assertTrue(all(op=="describe" for op,kw in self.client.calls))


if __name__=="__main__":unittest.main()
