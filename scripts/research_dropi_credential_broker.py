"""Write-only Unix-socket broker for the Intelligence Dropi credential.

No calls to Dropi, credential reads, frame logging, or pilot activation. AWS
STS identity and Secrets Manager metadata/write APIs are used.
The systemd socket is a privileged deployment boundary; only UID 33 is admitted.
"""
import json
import os
import re
import socket
import struct
import time

NAME="bakata/research/dropify/intelligence"
CANDIDATE_NAME="bakata/candidate/research/dropify/intelligence"
WRITER_ROLE = "BakataIntelligenceDropiCredentialWriter"
CANDIDATE_WRITER_ROLE = "BakataCandidateDropiCredentialWriter"
REQUEST="bakata-dropi-credential-request-v2"
STORE_ID="1"
STORE_NAME=r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,62}[A-Za-z0-9])?"
RESPONSE="bakata-dropi-credential-response-v1"
MAX_FRAME=4096


def unique(pairs):
    data={}
    for k,v in pairs:
        if k in data:
            raise ValueError("Duplicate key")
        data[k]=v
    return data


def decode(frame):
    if type(frame) is not bytes or not 1<len(frame)<=MAX_FRAME or not frame.endswith(b"\n"):
        raise ValueError("Invalid frame")
    d=json.loads(frame,object_pairs_hook=unique)
    if not isinstance(d,dict) or d.get("schema")!=REQUEST:
        raise ValueError("Invalid request")
    store=d.get("store_name")
    if not isinstance(store,str) or not re.fullmatch(STORE_NAME,store):
        raise ValueError("Invalid store")
    keys={"schema","op","store_name"}
    if d.get("op")=="status" and set(d)==keys:
        return d
    if (d.get("op")!="save" or set(d)!=keys|{"token","replace","request_id"}
            or not isinstance(d["token"],str) or not re.fullmatch(r"[!-~]{1,1000}",d["token"])
            or type(d["replace"]) is not bool or not isinstance(d["request_id"],str)
            or not re.fullmatch(r"[0-9a-f]{32}",d["request_id"])):
        raise ValueError("Invalid save")
    return d


def error_code(exc):
    response=getattr(exc,"response",None)
    return response.get("Error",{}).get("Code") if isinstance(response,dict) else None


class Broker:
    def __init__(self,client,account,role=WRITER_ROLE):
        if role not in (WRITER_ROLE,CANDIDATE_WRITER_ROLE):
            raise ValueError("Unapproved writer role")
        self.candidate=role==CANDIDATE_WRITER_ROLE
        self.name=CANDIDATE_NAME if self.candidate else NAME
        if not re.fullmatch(r"[0-9]{12}",account):
            raise ValueError("Explicit AWS account required")
        self.client=client
        self.arn=re.compile(r"arn:aws:secretsmanager:us-east-1:"+account+r":secret:"+re.escape(self.name)+r"-[A-Za-z0-9]{6}")

    def metadata(self):
        try:
            m=self.client.describe_secret(SecretId=self.name)
        except Exception as exc:
            if error_code(exc)=="ResourceNotFoundException" and not self.candidate:
                return None
            raise
        if (not self.arn.fullmatch(m.get("ARN","")) or m.get("Name")!=self.name
                or m.get("DeletedDate") is not None or m.get("RotationEnabled",False) is not False):
            raise ValueError("Secret identity mismatch")
        if self.candidate:
            tags=m.get("Tags",[])
            if not isinstance(tags,list) or [t.get("Value") for t in tags if t.get("Key")=="environment"]!=["candidate"]:
                raise ValueError("Candidate tag mismatch")
        description=m.get("Description","")
        match=re.fullmatch(r"Bakata Intelligence store 1 name ("+STORE_NAME+r")",description)
        stages=m.get("VersionIdsToStages",{} if self.candidate else None)
        if match is None or not isinstance(stages,dict):
            raise ValueError("Secret metadata mismatch")
        if self.candidate and not stages:
            return m["ARN"],match.group(1),None
        current=[v for v,s in stages.items() if isinstance(s,list) and "AWSCURRENT" in s]
        if len(current)!=1 or not re.fullmatch(r"[A-Za-z0-9-]{32,64}",current[0]):
            raise ValueError("Current secret version uncertain")
        return m["ARN"],match.group(1),current[0]

    def execute(self,d):
        # Decode again at the public boundary is unnecessary: server always calls decode.
        try:
            meta=self.metadata()
            store=d["store_name"]
            if meta is not None and meta[1]!=store:
                return "store-mismatch"
            configured=meta is not None and meta[2] is not None
            if d["op"]=="status":
                return "configured" if configured else "missing"
            if configured and not d["replace"]:
                return "exists"
            if not configured and d["replace"]:
                return "missing"
            envelope=json.dumps({"schema":"bakata-dropify-research-secret-v1","store_id":STORE_ID,"token":d["token"]},
                                separators=(",",":"),ensure_ascii=True)
            if meta is None:
                if self.candidate:
                    return "uncertain"
                result=self.client.create_secret(Name=self.name,Description="Bakata Intelligence store "+STORE_ID+" name "+store,
                    ClientRequestToken=d["request_id"],SecretString=envelope)
            else:
                result=self.client.put_secret_value(SecretId=meta[0],ClientRequestToken=d["request_id"],
                    SecretString=envelope,VersionStages=["AWSCURRENT"])
            if (not self.arn.fullmatch(result.get("ARN","")) or result.get("Name")!=self.name
                    or result.get("VersionId")!=d["request_id"]
                    or (meta is not None and result["ARN"]!=meta[0])):
                return "uncertain"
            return "saved"
        except Exception:
            # Never expose SDK exceptions, service payloads, or request data.
            return "uncertain"


def reply(conn,status):
    conn.sendall(json.dumps({"schema":RESPONSE,"status":status},separators=(",",":")).encode()+b"\n")


def handle(conn,broker,allowed_uid=33):
    conn.settimeout(2)
    peer=conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i"))
    _,uid,_=struct.unpack("3i",peer)
    if uid!=allowed_uid:
        return
    try:
        frame=bytearray()
        end=time.monotonic()+2
        while len(frame)<=MAX_FRAME:
            conn.settimeout(max(.001,end-time.monotonic()))
            if time.monotonic()>=end:
                raise TimeoutError("Frame deadline")
            part=conn.recv(min(1024,MAX_FRAME+1-len(frame)))
            if not part:
                break
            frame.extend(part)
        request=decode(bytes(frame))
    except Exception:
        reply(conn,"blocked")
        return
    finally:
        if 'frame' in locals():
            frame[:]=b"\0"*len(frame)
    try:
        status=broker.execute(request)
        reply(conn,status)
    finally:
        request.pop("token",None)


def validate_writer_identity(identity, account, role=WRITER_ROLE):
    if (role not in (WRITER_ROLE, CANDIDATE_WRITER_ROLE)
            or not re.fullmatch(r"[0-9]{12}", account)
            or not isinstance(identity, dict) or identity.get("Account") != account
            or not re.fullmatch(r"arn:aws:sts::" + account + ":assumed-role/"
                                + re.escape(role) + r"/[A-Za-z0-9+=,.@_-]{2,64}",
                                identity.get("Arn", ""))):
        raise ValueError("Dedicated temporary writer identity required")


def main():
    import boto3
    from botocore.config import Config
    # Only the explicitly configured SDK credential chain in this separate service;
    # no keys or AWS credential files are mounted into WordPress.
    account = os.environ["BAKATA_AWS_ACCOUNT_ID"]
    role = os.environ.get("BAKATA_WRITER_ROLE", WRITER_ROLE)
    if os.environ.get("LISTEN_PID")!=str(os.getpid()) or os.environ.get("LISTEN_FDS")!="1":
        raise ValueError("Systemd socket activation required")
    config=Config(connect_timeout=2,read_timeout=3,retries={"total_max_attempts":1})
    session=boto3.Session(profile_name="bakata-dropi-writer",region_name="us-east-1")
    sts=session.client("sts",endpoint_url="https://sts.us-east-1.amazonaws.com",config=config)
    try:
        validate_writer_identity(sts.get_caller_identity(), account, role)
    finally:
        sts.close()
    client=session.client("secretsmanager",region_name="us-east-1",
        endpoint_url="https://secretsmanager.us-east-1.amazonaws.com",config=config)
    broker=Broker(client,account,role)
    with socket.socket(fileno=3) as listener:
        if listener.family!=socket.AF_UNIX or listener.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN)!=1:
            raise ValueError("Expected local listening socket")
        while True:
            conn,_=listener.accept()
            with conn:
                try:
                    handle(conn,broker)
                except Exception:
                    pass


if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Credential broker unavailable") from None
