# Diagnostics

## Verbose output

Use `--verbose` before the command to show the output of the native commands on stderr:

```bash
sudo runnerctl -c frontend.toml --verbose reconcile frontend
```

Without `--verbose`, a successful change hides only its routine lines, such as the progress of an image pull.
Each other line stays visible, so that you see a warning. A successful query prints nothing.
When a command fails or times out, runnerctl shows its whole stdout and stderr.
This output names no command arguments.
runnerctl replaces GitLab Runner tokens, proxy values and the credentials of a URL with `<redacted>`.
Some commands can print a secret: the registration, the Runner verification and the inspection of the manager container.
Their output stays hidden in both modes, also after a failure.
The health check drops the HTTP response body and ignores a `.curlrc` file.

## Errors

A failed operation prints one line that starts with `runnerctl:` on stderr.
A timeout prints `runnerctl: operation timed out; rerun the selected operation`.
[Commands](reference/commands.md) lists each exit status. The status of a removal preview is not an error.

## Tokens

- `remove` passes the stored token to curl only on stdin.
- No token goes into arguments, logs, progress output or error messages.
