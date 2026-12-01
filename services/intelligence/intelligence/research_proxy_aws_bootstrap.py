"""AWS Secrets Manager adapter for the isolated proxy's fixture mTLS package.

The caller supplies a boto3-compatible client. This module has no provider
transport, logging, retry loop or worker delivery path. It is intentionally
separate from ECS native secret injection because it must send both
``VersionId`` and ``VersionStage=AWSCURRENT`` in one request.
"""
from dataclasses import dataclass
import asyncio
import json
import os
import re
import time
from pathlib import Path

from .research_mtls_package import MAX_RAW,descriptor,materialize
from .research_secret_stages import has_exact_current_stage


_ARN=re.compile(
    r"arn:aws:secretsmanager:us-east-1:([0-9]{12}):secret:"
    r"bakata/research/fixture/(fixture-[a-z0-9-]{1,40})/proxy-[A-Za-z0-9]{6}$"
)
_VERSION=re.compile(r"[A-Za-z0-9-]{32,64}$")


def secrets_manager_client():
    """Create one regional SDK client with a single bounded API attempt."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        config=Config(
            connect_timeout=3,
            read_timeout=5,
            retries={"total_max_attempts":1,"mode":"standard"},
        ),
    )


@dataclass(frozen=True,slots=True)
class ProxyPackageBinding:
    arn:str
    version:str
    account:str
    package:dict

    def __post_init__(self):
        match=_ARN.fullmatch(self.arn) if isinstance(self.arn,str) else None
        if (match is None or match.group(1)!=self.account
            or not isinstance(self.version,str) or _VERSION.fullmatch(self.version) is None):
            raise ValueError("Invalid pinned proxy package binding")
        if (not isinstance(self.package,dict) or self.package.get("role")!="proxy"
            or self.package.get("run")!=match.group(2)):
            raise ValueError("Invalid proxy package scope")


def read_and_materialize(client,binding,root,*,clock):
    """Read exactly one current, pinned package and return safe metadata only."""
    if not isinstance(binding,ProxyPackageBinding):
        raise ValueError("Explicit proxy package binding required")
    try:
        package=descriptor(binding.package,now=int(clock()))
        response=client.get_secret_value(
            SecretId=binding.arn,VersionId=binding.version,VersionStage="AWSCURRENT")
        if not isinstance(response,dict):
            raise ValueError()
        raw=response.get("SecretString")
        if (response.get("ARN")!=binding.arn or response.get("VersionId")!=binding.version
            or not has_exact_current_stage(response)
            or "SecretBinary" in response or not isinstance(raw,str)
            or not 0<len(raw.encode("utf-8"))<=MAX_RAW):
            raise ValueError()
        return materialize(raw.encode("utf-8"),package,root,clock=clock)
    except Exception:
        raise ValueError("Pinned proxy package unavailable; stop without retry") from None


def run_from_environment():
    """Bootstrap then start only the synthetic proxy runtime.

    All selectors and the non-secret descriptor are explicit environment
    bindings. Package bytes are never placed in environment, argv, logs or
    return values. The container must provide a fresh private writable mount
    owned by its non-root UID at ``BAKATA_PROXY_PACKAGE_ROOT``.
    """
    try:
        account=os.environ["BAKATA_PROXY_PACKAGE_ACCOUNT"]
        arn=os.environ["BAKATA_PROXY_PACKAGE_ARN"]
        version=os.environ["BAKATA_PROXY_PACKAGE_VERSION"]
        package=json.loads(os.environ["BAKATA_PROXY_PACKAGE_DESCRIPTOR"])
        root=Path(os.environ["BAKATA_PROXY_PACKAGE_ROOT"])
        binding=ProxyPackageBinding(arn,version,account,package)
        result=read_and_materialize(
            secrets_manager_client(),binding,root,clock=time.time)
        bundle=root/"bundle"
        os.environ.update({
            "BAKATA_RESEARCH_PROXY_ENABLED":"1",
            "BAKATA_RESEARCH_PROXY_FIXTURE":"1",
            "BAKATA_PROXY_CERT_FILE":str(bundle/"leaf.pem"),
            "BAKATA_PROXY_KEY_FILE":str(bundle/"leaf.key"),
            "BAKATA_PROXY_CA_FILE":str(bundle/"ca.pem"),
            "BAKATA_PROXY_CLIENT_SHA256":package["peer"],
        })
        print(json.dumps(result,sort_keys=True,separators=(",",":")),flush=True)
        from .research_proxy import main as proxy_main
        asyncio.run(proxy_main())
    except Exception:
        raise SystemExit("Pinned proxy bootstrap blocked; no retry") from None


if __name__=="__main__":
    run_from_environment()
