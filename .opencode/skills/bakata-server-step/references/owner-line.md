# The line for the owner

PowerShell. `$k` is the path of her SSH key; replace `NAME`, `IP` and `SHA256` of the package.

```powershell
scp -i $k "$HOME\Documents\bakata-deploy\NAME.tgz" ubuntu@IP:/tmp/; if ($?) { ssh -t -i $k ubuntu@IP 'sudo install -d -m 700 /root/NAME && sudo install -m 600 /tmp/NAME.tgz /root/NAME/NAME.tgz && sudo sha256sum /root/NAME/NAME.tgz | grep -q ^SHA256 && sudo tar -xzf /root/NAME/NAME.tgz -C /root/NAME && sudo bash /root/NAME/step.sh || echo NO-COMPLETADO' }
```

- Use a new `NAME` for every package, so two attempts never share a folder.
- Read only: `ssh -i $k ubuntu@IP 'sudo cat /real/path; echo ===FIN' > "$HOME\Documents\bakata-deploy\NAME.txt"`

## What the script must do

`infra/nginx/showcase.sh` is the model: it ran on the host and was reviewed. Start from it and keep:

1. `stop` before any change when root, the lock, the service or the installed file is not as expected.
2. Already applied: check and leave. Never undo what this run did not do.
3. Validate before reloading. An invalid file goes back at once, even if the run is interrupted.
4. After reloading, a failed check of an opening restores the closed state. A closing stays closed.
5. Keep the owner and mode of the original file. Do not print the content of a file that may hold secrets.
6. One final line in Spanish that says what the public sees now.
