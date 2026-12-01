"""Strict validation helpers for AWS Secrets Manager stage labels."""


def has_exact_current_stage(response):
    """Accept only a typed AWS stage list containing the exact AWSCURRENT label."""
    if not isinstance(response, dict):
        return False
    stages=response.get("VersionStages")
    return (type(stages) is list
            and all(type(stage) is str for stage in stages)
            and "AWSCURRENT" in stages)
