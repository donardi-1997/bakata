# Traps of the Windows machine

| Sign | Cause | Do |
| --- | --- | --- |
| A path turns into `C:/Program Files/Git/...` in Docker | Git Bash rewrites it | `MSYS_NO_PATHCONV=1`, and `cygpath -m` for mounts |
| Same file, other sha256 | Python wrote CRLF | `open(..., newline='\n')` |
| `bash.EXE` under `system32` | WSL's bash instead of Git's | Put `C:\Program Files\Git\usr\bin` first in `PATH` |
| `python` opens the Store | Windows alias | Use the full path of the interpreter |
| A PHP test cannot open sockets or sign | Extensions missing in local PHP | Run it in the pinned PHP image, as `ci.yml` does |
| Tests about owners or symlinks fail | Not available on Windows | Run them in `python:3.12-slim` |
| A quoted remote command arrives broken | PowerShell 5.1 drops inner double quotes | Write it without them |
| `grep -r` misses a configuration | It skips symlinks | `grep -R`, or ask the program itself |
