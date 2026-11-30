"""AWS Secrets Manager adapter for the isolated proxy's fixture mTLS package.

The caller supplies a boto3-compatible client. This module has no provider
transport, logging, retry loop or worker delivery path. It is intentionally
separate from ECS native secret injection because it must send both
``VersionId`` and ``VersionStage=AWSCURRENT`` in one request.
"""
from dataclasses import dataclass
import re

from .research_mtls_package import MAX_RAW,descriptor,materialize


_ARN=re.compile(
    r"arn:aws:secretsmanager:us-east-1:([0-9]{12}):secret:"
    r"bakata/research/fixture/(fixture-[a-z0-9-]{1,40})/proxy-[A-Za-z0-9]{6}$"
)
_VERSION=re.compile(r"[A-Za-z0-9-]{32,64}$")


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
        raw=response.get("SecretString")
        if (not isinstance(response,dict) or response.get("ARN")!=binding.arn
            or response.get("VersionId")!=binding.version
            or "AWSCURRENT" not in response.get("VersionStages",[])
            or "SecretBinary" in response or not isinstance(raw,str)
            or not 0<len(raw.encode("utf-8"))<=MAX_RAW):
            raise ValueError()
        return materialize(raw.encode("utf-8"),package,root,clock=clock)
    except Exception:
        raise ValueError("Pinned proxy package unavailable; stop without retry") from None
