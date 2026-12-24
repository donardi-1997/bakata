"""One operator credential snapshot for an accreditation process."""
from host_agent_sdk import provisioned_session


def frozen_credentials():
    import boto3

    # Credential selection is the operator's provisioned session. Once
    # selected, neither STS nor the evidence operations refresh/reselect it.
    source = provisioned_session(boto3).get_credentials()
    if source is None:
        raise ValueError("operator-credentials-unavailable")
    return source.get_frozen_credentials()


def boto_session(credentials):
    import boto3

    return provisioned_session(
        boto3, aws_access_key_id=credentials.access_key,
        aws_secret_access_key=credentials.secret_key,
        aws_session_token=credentials.token)
