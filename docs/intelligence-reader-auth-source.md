# BIF-01C — dedicated reader identity source candidate

The installed signing helper v1.8.6 SHA-256 matches the official Linux
x86-64 distribution published at
https://docs.aws.amazon.com/rolesanywhere/latest/userguide/credential-helper.html
(checksum 3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d).
Prior SSM evidence recorded the same hash. No binary replacement.

The new internal probe binds the fixed production reader certificate, role,
anchor and profile; verifies local ownership and the official binary hash;
requests a 900-second session once; validates the credential envelope and
calls regional STS using explicit temporary credentials. It returns only
sanitized identity status. No secret retrieval, provider traffic, refresh,
default credential fallback, service installation or CLI is added.

Unit tests use only mocked helper and STS. Before any real invocation,
review the clean host process and SDK configuration, certificate validity
and CA binding, independent lifecycle gate, and activation/disable
procedure. A passed identity probe does not prove effective secret read or
immediate session revocation. Never print helper stdout or SDK debug logs.
The code is a candidate and the reader remains disabled.
